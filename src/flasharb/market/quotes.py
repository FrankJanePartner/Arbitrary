from decimal import Decimal, localcontext

from ..models import Quote


def quote_evidence(quote, token, premium_bps):
    """Human-readable same-token round trip, never an execution eligibility decision."""
    premium = (quote.amount_in * premium_bps + 9999) // 10000
    with localcontext() as context:
        context.prec = 100
        scale = Decimal(10) ** token.decimals
        surplus = quote.amount_out - quote.amount_in
        return {
            "asset": token.symbol,
            "asset_address": token.address,
            "asset_decimals": token.decimals,
            "block": quote.block_number,
            "amount_in": str(quote.amount_in),
            "amount_out": str(quote.amount_out),
            "input_token": str(Decimal(quote.amount_in) / scale),
            "output_token": str(Decimal(quote.amount_out) / scale),
            "return_bps": str(Decimal(surplus) * 10000 / quote.amount_in),
            "flash_loan_fee_token": str(Decimal(premium) / scale),
            "flash_surplus_before_other_costs_token": str(Decimal(surplus - premium) / scale),
            "own_capital_surplus_before_other_costs_token": str(Decimal(surplus) / scale),
            "dex_fees_and_price_impact_in_quote": True,
            "costs_not_deducted": ["gas", "merchant_share", "slippage_allowance", "safety_buffer"],
            "execution_eligible": None,
        }


class QuoteService:
    def __init__(self, config, rpc):
        self.config = config
        self.rpc = rpc
        self.quotes = 0
        self.segment_cache_hits = 0
        self._search_cache = {}

    async def _search_segment(self, venue, segment, current, block):
        # Search only: execution refreshes use the uncached detailed path. Never
        # cache moving block tags, failures, or results across QuoteService scans.
        key = (block, venue.router.lower(), venue.quoter,
               tuple((h.kind, h.pool.lower(), h.token_in.lower(), h.token_out.lower(), h.fee)
                     for h in segment), current)
        cacheable = type(block) is int
        if cacheable and key in self._search_cache:
            self.segment_cache_hits += 1
            return self._search_cache[key]
        if segment[0].kind == 3:
            if self.config.chain_id != 8453 or any(h.fee not in (0,1) for h in segment):
                raise ValueError("unsupported Aerodrome route")
            from ..own_capital.market import validate_aerodrome
            validate_aerodrome(self.config.chain_id,venue.router,venue.factory)
            result = await self.rpc.contract_call(venue.router,
                "getAmountsOut(uint256,(address,address,bool,address)[])",
                ["uint256","(address,address,bool,address)[]"],
                [current,[(h.token_in,h.token_out,bool(h.fee),venue.factory) for h in segment]],
                ["uint256[]"],block)
            if len(result[0]) != len(segment)+1 or result[0][0] != current:
                raise ValueError("malformed Aerodrome quote")
            output = result[0][-1]
        elif segment[0].kind == 0:
            result = await self.rpc.contract_call(
                venue.router, "getAmountsOut(uint256,address[])",
                ["uint256", "address[]"],
                [current, [segment[0].token_in, *[hop.token_out for hop in segment]]],
                ["uint256[]"], block,
            )
            output = result[0][-1]
        else:
            if not venue.quoter:
                raise ValueError("missing verified quoter")
            path = bytearray.fromhex(segment[0].token_in.removeprefix("0x"))
            for hop in segment:
                path.extend(hop.fee.to_bytes(3, "big"))
                path.extend(bytes.fromhex(hop.token_out.removeprefix("0x")))
            result = await self.rpc.contract_call(
                venue.quoter, "quoteExactInput(bytes,uint256)",
                ["bytes", "uint256"], [bytes(path), current],
                ["uint256", "uint160[]", "uint32[]", "uint256"], block,
            )
            output = result[0]
        if output <= 0:
            raise ValueError("zero quote")
        if cacheable:
            if len(self._search_cache) >= 256:
                self._search_cache.pop(next(iter(self._search_cache)))
            self._search_cache[key] = output
        return output

    async def quote_route(self, route, amount, block, detailed=True):
        self.quotes += 1
        if not detailed:
            return await self._quote_route_batched(route, amount, block)
        current = amount
        outputs = []
        for hop in route.hops:
            venue = next(v for v in self.config.venues if v.router.lower() == hop.router.lower())
            if venue.kind == 3:
                current = await self._search_segment(venue,[hop],current,block)
            elif venue.kind:
                if not venue.quoter:
                    raise ValueError("missing verified quoter")
                result = await self.rpc.contract_call(
                    venue.quoter,
                    "quoteExactInputSingle((address,address,uint256,uint24,uint160))",
                    ["(address,address,uint256,uint24,uint160)"],
                    [(hop.token_in, hop.token_out, current, hop.fee, 0)],
                    ["uint256", "uint160", "uint32", "uint256"],
                    block,
                )
                current = result[0]
            else:
                result = await self.rpc.contract_call(
                    venue.router,
                    "getAmountsOut(uint256,address[])",
                    ["uint256", "address[]"],
                    [current, [hop.token_in, hop.token_out]],
                    ["uint256[]"],
                    block,
                )
                current = result[0][-1]
            if current <= 0:
                raise ValueError("zero quote")
            outputs.append(current)
        return Quote(
            route=route,
            block_number=block,
            amount_in=amount,
            amount_out=current,
            hop_outputs=outputs,
        )

    async def _quote_route_batched(self, route, amount, block):
        """Quote contiguous same-venue hops together for route-size search."""
        current = amount
        index = 0
        while index < len(route.hops):
            first = route.hops[index]
            venue = next(v for v in self.config.venues if v.router.lower() == first.router.lower())
            end = index + 1
            while (
                end < len(route.hops)
                and route.hops[end].router.lower() == first.router.lower()
                and route.hops[end].kind == first.kind
            ):
                end += 1
            segment = route.hops[index:end]
            current = await self._search_segment(venue, segment, current, block)
            index = end
        return Quote(
            route=route,
            block_number=block,
            amount_in=amount,
            amount_out=current,
            hop_outputs=[],
        )
