"""Pinned-block identity and liquidity checks for compatible V2/V3 venues."""
from itertools import combinations

from eth_abi import decode, encode
from web3 import Web3

from ..models import Pool


ZERO = "0x" + "0" * 40
AERO_ROUTER = "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43"
AERO_FACTORY = "0x420DD381b31aEf6683db6B902084cB0FFECe40Da".lower()


def validate_aerodrome(chain_id,router,factory):
    if chain_id != 8453 or router.lower() != AERO_ROUTER or factory.lower() != AERO_FACTORY:
        raise ValueError("unsupported Aerodrome chain or deployment")


async def reads(rpc, calls, block, batch=False):
    if not batch:
        return [await rpc.contract_call(to, sig, types, args, outputs, block)
                for to, sig, types, args, outputs in calls]
    result = []
    for offset in range(0, len(calls), 20):
        chunk = calls[offset:offset + 20]
        requests = [("eth_call", [{"to": Web3.to_checksum_address(to), "data": "0x" +
                    (Web3.keccak(text=sig)[:4] + encode(types, args)).hex()}, hex(block)])
                    for to, sig, types, args, _ in chunk]
        raw = await rpc.batch_calls(requests)
        result.extend(decode(call[4], bytes.fromhex(value[2:]))
                      for call, value in zip(chunk, raw, strict=True))
    return result


async def verify_tokens(chain, rpc, block, batch=False):
    result = await reads(rpc, [(t.address, "decimals()", [], [], ["uint8"])
                             for t in chain.tokens], block, batch)
    for token, (decimals,) in zip(chain.tokens, result, strict=True):
        if decimals != token.decimals:
            raise ValueError("token_decimals_mismatch")
        if await rpc.call("eth_getCode", [token.address, hex(block)]) in ("0x", "0x0"):
            raise ValueError("token_has_no_code")


async def verify_venue(venue, rpc, block):
    for address in {venue.factory, venue.router, venue.quoter} - {None}:
        if await rpc.call("eth_getCode", [address, hex(block)]) in ("0x", "0x0"):
            raise ValueError("venue_has_no_code")
    for address in (venue.router, venue.quoter) if venue.kind in (1,2) else (venue.router,):
        # SwapRouter02 inherits v3-periphery's factory() getter. Its constructor
        # parameter is named factoryV3, but that is not an exposed getter.
        signature = "defaultFactory()" if venue.kind == 3 else "factory()"
        factory = (await rpc.contract_call(address, signature, [], [], ["address"], block))[0]
        if factory.lower() != venue.factory.lower():
            raise ValueError("venue_factory_mismatch")


async def verify_pool(venue, a, b, fee, rpc, block, min_reserve="1", batch=False):
    signature = "getPool(address,address,uint24)" if venue.kind else "getPair(address,address)"
    types = ["address", "address", "uint24"] if venue.kind else ["address", "address"]
    args = [a.address, b.address, fee] if venue.kind else [a.address, b.address]
    if venue.kind == 3:
        if fee not in (0,1):
            raise ValueError("invalid stable selector")
        signature,types,args = "getPool(address,address,bool)",["address","address","bool"],[a.address,b.address,bool(fee)]
        if (await rpc.contract_call(venue.factory,"isPaused()",[],[],["bool"],block))[0]:
            return None,"factory_paused"
    address = (await rpc.contract_call(venue.factory, signature, types, args, ["address"], block))[0]
    if address.lower() == ZERO:
        return None, "pool_absent"
    calls = [(address, sig + "()", [], [], ["address"]) for sig in ("token0", "token1", "factory")]
    info = await reads(rpc, calls, block, batch)
    token0, token1, factory = [item[0] for item in info]
    if {token0.lower(), token1.lower()} != {a.address.lower(), b.address.lower()}:
        raise ValueError("pool_tokens_mismatch")
    if factory.lower() != venue.factory.lower():
        raise ValueError("pool_factory_mismatch")
    if await rpc.call("eth_getCode", [address, hex(block)]) in ("0x", "0x0"):
        raise ValueError("pool_has_no_code")
    if venue.kind == 3:
        stable,member = await reads(rpc,[(address,"stable()",[],[],["bool"]),
            (venue.factory,"isPool(address)",["address"],[address],["bool"])],block,batch)
        if stable[0] != bool(fee) or not member[0]:
            raise ValueError("Aerodrome pool identity mismatch")
        reserves = await rpc.contract_call(address,"getReserves()",[],[],["uint256"]*3,block)
        if min(reserves[:2]) <= 0:
            return None,"empty_reserves"
    elif venue.kind:
        state = await reads(rpc, [(address, "fee()", [], [], ["uint24"]),
            (address, "liquidity()", [], [], ["uint128"]),
            (address, "slot0()", [], [], ["uint160", "int24", "uint16", "uint16", "uint16", "uint32", "bool"])], block, batch)
        if state[0][0] != fee:
            raise ValueError("pool_fee_mismatch")
        if state[1][0] <= 0 or state[2][0] <= 0 or not state[2][6]:
            return None, "no_active_liquidity_or_locked"
    else:
        reserves = (await rpc.contract_call(address, "getReserves()", [], [],
                                           ["uint112", "uint112", "uint32"], block))
        if min(reserves[:2]) <= 0:
            return None, "empty_reserves"
    balances = await reads(rpc, [(t.address, "balanceOf(address)", ["address"], [address],
                                 ["uint256"]) for t in (a, b)], block, batch)
    from decimal import Decimal
    if any(Decimal(balance[0]) / 10**token.decimals < Decimal(min_reserve)
           for token, balance in zip((a, b), balances, strict=True)):
        return None, "below_token_unit_liquidity_floor"
    return Pool(address=address, token0=token0, token1=token1, venue=venue, fee=fee), "verified"


def pool_tasks(chain):
    # Round-robin venues across pairs, fee tiers across venues, avoiding one-DEX bias.
    pairs = list(combinations(chain.tokens, 2))
    return [(v, a, b, fees[i]) for a, b in pairs
            for i in range(max((len(v.fee_tiers) if v.kind else 1) for v in chain.venues))
            for v in chain.venues
            if i < len(fees := (v.fee_tiers if v.kind else [0]))]
