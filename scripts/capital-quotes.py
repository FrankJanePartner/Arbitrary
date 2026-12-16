"""Bounded, unsigned small-size route audit. Quotes are not execution profit."""
import argparse
import asyncio
import json
from decimal import Decimal, localcontext
from pathlib import Path

from dotenv import load_dotenv
from web3 import Web3

from flasharb.config import load_config, verify_chain
from flasharb.market.pools import discover_pools
from flasharb.market.quotes import QuoteService
from flasharb.market.rpc import (from_config, RpcQuotaExceeded, RpcRateLimited)
from flasharb.strategy.cycles import find_cycles


def raw_amounts(values, decimals):
    with localcontext() as ctx:
        ctx.prec = 100
        amounts = []
        for value in values:
            amount = Decimal(value)
            if not amount.is_finite() or not 0 < amount <= 1000:
                raise ValueError("quote amount must be finite, positive and at most 1000 tokens")
            raw = amount * 10**decimals
            if raw != raw.to_integral_value():
                raise ValueError("quote amount exceeds token precision")
            amounts.append(int(raw))
        if not 1 <= len(amounts) <= 5 or len(set(amounts)) != len(amounts):
            raise ValueError("choose one to five distinct amounts")
        return amounts


def human(raw, decimals):
    with localcontext() as ctx:
        ctx.prec = 100
        return str(Decimal(raw) / Decimal(10)**decimals)


async def compare_quote(qs, route, amount, block, tokens):
    """Retain the successful batched quote even if the per-hop check fails."""
    token = tokens[route.hops[0].token_in.lower()]
    row = {"amount_in_raw": str(amount), "input_token": human(amount, token.decimals),
           "asset": token.symbol, "block": block, "execution_eligible": None,
           "costs_not_deducted": ["gas", "merchant_share", "slippage_allowance",
                                  "safety_buffer", "oracle_valuation_uncertainty"]}
    try:
        batched = await qs.quote_route(route, amount, block, detailed=False)
        row.update(batched_output_raw=str(batched.amount_out),
                   batched_output_token=human(batched.amount_out, token.decimals),
                   quoted_surplus_token=human(batched.amount_out - amount, token.decimals))
        detailed = await qs.quote_route(route, amount, block, detailed=True)
        row.update(detailed_output_raw=str(detailed.amount_out),
                   detailed_output_token=human(detailed.amount_out, token.decimals),
                   exact_match=batched.amount_out == detailed.amount_out,
                   difference_raw=str(detailed.amount_out - batched.amount_out), hops=[])
        current = amount
        for hop, output in zip(route.hops, detailed.hop_outputs, strict=True):
            input_token = tokens[hop.token_in.lower()]
            output_token = tokens[hop.token_out.lower()]
            row["hops"].append({"pool": hop.pool, "router": hop.router,
                "fee_tier": hop.fee, "token_in": input_token.symbol,
                "token_out": output_token.symbol,
                "input": human(current, input_token.decimals),
                "output": human(output, output_token.decimals)})
            current = output
        row["status"] = "QUOTES_MATCH" if row["exact_match"] else "QUOTE_MISMATCH"
    except Exception as error:
        row.update(status="QUOTE_CHECK_FAILED", reason=type(error).__name__)
        if isinstance(error, (RpcQuotaExceeded, RpcRateLimited)):
            # The caller persists this partial row before ending the bounded session.
            row["abort_session"] = True
    return row


def diverse_starts(routes):
    """Interleave first-pool groups without dropping or duplicating any route."""
    groups = {}
    for route in routes:
        first = route.hops[0]
        groups.setdefault((first.router.lower(), first.pool.lower()), []).append(route)
    result = []
    for index in range(max((len(g) for g in groups.values()), default=0)):
        result.extend(group[index] for group in groups.values() if index < len(group))
    return result


async def audit(config, chain, amounts, route_count, offset, limit, rpc, diverse=False):
    result = {"chain_id": chain.chain_id, "network": chain.name, "broadcast": False,
              "status": "BLOCKED", "routes": [], "gas_estimated": False,
              "executor_simulated": False, "funding_required": False,
              "warning": "Quote research only; no own-capital executable net profit evaluated"}
    rpc.max_attempts = 1
    rpc.session_call_limit = limit
    try:
        await rpc.check_chain()
        head = await rpc.head(chain.max_head_age)
        block = int(head['number'], 16)
        result.update(block=block, block_hash=head['hash'])
        verified = await verify_chain(chain, rpc, block)
        if not verified.ok:
            result['reason'] = 'integration_verification_failed'
            return result
        tokens = {t.address.lower(): t for t in chain.tokens}
        for asset in chain.tokens:
            (decimals,) = await rpc.contract_call(asset.address, 'decimals()', [], [], ['uint8'], block)
            if decimals != asset.decimals:
                raise ValueError('token decimals mismatch')
        token = next(t for t in chain.tokens if t.loan and t.symbol == 'USDC')
        sizes = raw_amounts(amounts, token.decimals)
        pools = await discover_pools(chain, rpc, block)
        routes = [r for r in find_cycles(pools, chain_id=chain.chain_id)
                  if r.hops[0].token_in.lower() == token.address.lower()]
        if diverse:
            routes = diverse_starts(routes)
        result['route_selection'] = 'diverse_first_pools' if diverse else 'original_order'
        selected = (routes + routes)[offset % len(routes):offset % len(routes) + min(route_count, len(routes))] if routes else []
        result.update(pools_found=len(pools), routes_found=len(routes),
                      routes_selected=len(selected), route_offset=offset,
                      requested_token_amounts=amounts, asset=token.symbol)
        quotes = QuoteService(chain, rpc)
        for route in selected:
            outcome = {"route_id": Web3.keccak(text=route.model_dump_json()).hex(),
                       "route": route.model_dump(mode='json'),
                       "label": ' -> '.join([token.symbol] +
                                            [tokens[h.token_out.lower()].symbol for h in route.hops]),
                       "samples": []}
            result['routes'].append(outcome)
            for size in sizes:
                sample = await compare_quote(quotes, route, size, block, tokens)
                outcome['samples'].append(sample)
                if sample.get('abort_session'):
                    result.update(status='PARTIAL', reason=sample['reason'])
                    return result
        # Detect canonical-block changes during audit. Never approve trading here.
        final_block = await rpc.call('eth_getBlockByNumber', [hex(block), False])
        result['block_hash_unchanged'] = bool(final_block and final_block['hash'] == head['hash'])
        result['status'] = ('QUOTE_AUDIT_COMPLETED' if result['block_hash_unchanged']
                            else 'BLOCK_CHANGED_REPEAT_AUDIT')
    except Exception as error:
        result.update(status='PARTIAL' if result['routes'] else 'BLOCKED',
                      reason=type(error).__name__)
    finally:
        result['rpc_usage'] = rpc.usage_snapshot()
    return result


async def main(args):
    load_dotenv(Path.cwd() / '.env', override=False, interpolate=False)
    config = load_config(args.config)
    chain = next(c for c in config.chains if c.chain_id == args.chain)
    rpc = from_config(chain, config)
    try:
        result = await audit(config, chain, args.amounts, args.routes, args.route_offset,
                             args.rpc_limit, rpc, args.diverse_starts)
    finally:
        await rpc.close()
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2) + '\n')
    compact = {k: v for k, v in result.items() if k != 'routes'}
    compact['route_summary'] = [{"route": r['label'], "first_pool": r['route']['hops'][0]['pool'],
        "hop_fees": [h['fee'] for h in r['route']['hops']], "samples": [
        {k: s.get(k) for k in ('input_token', 'batched_output_token', 'quoted_surplus_token',
                              'exact_match', 'status', 'reason')} for s in r['samples']]}
        for r in result['routes']]
    print(json.dumps(compact, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('config/app.yaml'))
    parser.add_argument('--chain', type=int, required=True, choices=(1,137,43114,42161,8453,10))
    parser.add_argument('--amounts', nargs='+', default=['1','2','5'])
    parser.add_argument('--routes', type=int, default=4, choices=range(1,13))
    parser.add_argument('--route-offset', type=int, default=0)
    parser.add_argument('--diverse-starts', action='store_true',
                        help='Interleave different first pools; offsets use this alternate ordering')
    parser.add_argument('--rpc-limit', type=int, default=160, choices=range(20,301))
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    if args.route_offset < 0:
        parser.error('route offset must be nonnegative')
    asyncio.run(main(args))
