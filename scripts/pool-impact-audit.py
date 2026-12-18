"""Inspect V3 state and quote impact for one saved route, without signing."""
import argparse
import asyncio
import json
from decimal import Decimal, localcontext
from pathlib import Path

from dotenv import load_dotenv
from web3 import Web3

from flasharb.config import load_config
from flasharb.models import Route
from flasharb.market.rpc import from_config


def impact_numbers(sqrt_price, amount, output, fee, zero_for_one, in_decimals, out_decimals):
    if sqrt_price <= 0 or amount <= 0 or not 0 <= fee < 1_000_000:
        raise ValueError('invalid price/amount/fee')
    with localcontext() as ctx:
        ctx.prec = 100
        ratio = Decimal(sqrt_price)**2 / Decimal(2)**192
        rate = ratio if zero_for_one else 1 / ratio
        no_impact_raw = Decimal(amount) * rate
        after_fee_raw = no_impact_raw * (1 - Decimal(fee)/1_000_000)
        scale = Decimal(10)**out_decimals
        return {
            'input_token': str(Decimal(amount) / Decimal(10)**in_decimals),
            'spot_output_without_fees_or_impact': str(no_impact_raw / scale),
            'spot_output_after_nominal_fee': str(after_fee_raw / scale),
            'quoted_output_token': str(Decimal(output) / scale),
            'shortfall_vs_fee_adjusted_spot_bps': str((1 - Decimal(output)/after_fee_raw)*10000),
            'nominal_fee_percent': str(Decimal(fee)/10000),
        }


async def inspect_hop(chain, rpc, hop, amount, block):
    if hop.kind == 0:
        raise ValueError('this diagnostic supports V3 pools only')
    venue = next(v for v in chain.venues if v.router.lower() == hop.router.lower()
                 and v.kind == hop.kind and v.quoter)
    tokens = {t.address.lower(): t for t in chain.tokens}
    input_token, output_token = tokens[hop.token_in.lower()], tokens[hop.token_out.lower()]
    pool = Web3.to_checksum_address(hop.pool)
    t0 = (await rpc.contract_call(pool,'token0()',[],[],['address'],block))[0]
    t1 = (await rpc.contract_call(pool,'token1()',[],[],['address'],block))[0]
    fee = (await rpc.contract_call(pool,'fee()',[],[],['uint24'],block))[0]
    factory = (await rpc.contract_call(pool,'factory()',[],[],['address'],block))[0]
    if ({t0.lower(),t1.lower()} != {hop.token_in.lower(),hop.token_out.lower()}
        or fee != hop.fee or factory.lower() != venue.factory.lower()):
        raise ValueError('pool identity mismatch')
    expected_pool = (await rpc.contract_call(venue.factory,'getPool(address,address,uint24)',
        ['address','address','uint24'],[t0,t1,fee],['address'],block))[0]
    if expected_pool.lower() != pool.lower():
        raise ValueError('factory pool mismatch')
    for token in (input_token,output_token):
        decimals = (await rpc.contract_call(token.address,'decimals()',[],[],['uint8'],block))[0]
        if decimals != token.decimals:
            raise ValueError('token decimals mismatch')
    slot = await rpc.contract_call(pool,'slot0()',[],[],
        ['uint160','int24','uint16','uint16','uint16','uint8','bool'],block)
    liquidity = (await rpc.contract_call(pool,'liquidity()',[],[],['uint128'],block))[0]
    quoted = await rpc.contract_call(venue.quoter,
        'quoteExactInputSingle((address,address,uint256,uint24,uint160))',
        ['(address,address,uint256,uint24,uint160)'],
        [(hop.token_in,hop.token_out,amount,fee,0)],
        ['uint256','uint160','uint32','uint256'],block)
    return {'pool':pool,'token_in':input_token.symbol,'token_out':output_token.symbol,
            'fee':fee,'active_liquidity_raw':str(liquidity),'tick_before':slot[1],
            'sqrt_price_before':str(slot[0]),'sqrt_price_after':str(quoted[1]),
            'initialized_ticks_crossed':quoted[2],
            **impact_numbers(slot[0],amount,quoted[0],fee,t0.lower()==hop.token_in.lower(),
                             input_token.decimals,output_token.decimals)}


async def audit(chain, report, amount, rpc):
    rpc.max_attempts = 1
    rpc.session_call_limit = 48
    result = {'chain_id':chain.chain_id,'broadcast':False,'status':'BLOCKED','hops':[],
              'warning':'Pool/quote diagnostic, not executable or realized net profit'}
    try:
        if report['chain_id'] != chain.chain_id or not report.get('block_hash_unchanged'):
            raise ValueError('saved report is not a stable matching-chain audit')
        block, block_hash = report['block'], report['block_hash']
        await rpc.check_chain()
        before = await rpc.call('eth_getBlockByNumber',[hex(block),False])
        if not before or before['hash'] != block_hash:
            raise ValueError('saved block is no longer canonical')
        rows = [(r,s) for r in report['routes'] for s in r['samples']
                if s.get('status') == 'QUOTES_MATCH'
                and Decimal(s['input_token']) == Decimal(amount)]
        r,s = min(rows,key=lambda row: Decimal(row[1]['quoted_surplus_token']))
        route = Route(**r['route'])
        if route.chain_id != chain.chain_id:
            raise ValueError('route chain mismatch')
        result.update(block=block,block_hash=block_hash,route=r['label'],
                      selected_input_token=s['input_token'],route_id=r['route_id'])
        token_map = {t.address.lower():t for t in chain.tokens}
        for hop, saved in zip(route.hops,s['hops'],strict=True):
            token = token_map[hop.token_in.lower()]
            with localcontext() as ctx:
                ctx.prec = 100
                raw = Decimal(saved['input']) * 10**token.decimals
            if raw != raw.to_integral_value() or raw <= 0:
                raise ValueError('invalid saved hop input')
            evidence = await inspect_hop(chain,rpc,hop,int(raw),block)
            evidence['saved_output_token'] = saved['output']
            evidence['saved_output_matches'] = (
                Decimal(evidence['quoted_output_token']) == Decimal(saved['output']))
            result['hops'].append(evidence)
        after = await rpc.call('eth_getBlockByNumber',[hex(block),False])
        result['block_hash_unchanged'] = bool(after and after['hash'] == block_hash)
        result['status'] = 'POOL_AUDIT_COMPLETED' if result['block_hash_unchanged'] else 'BLOCK_CHANGED'
    except Exception as error:
        result.update(status='PARTIAL' if result['hops'] else 'BLOCKED',
                      reason=type(error).__name__)
    finally:
        result['rpc_usage'] = rpc.usage_snapshot()
    return result


async def main(args):
    load_dotenv(Path.cwd()/'.env',override=False,interpolate=False)
    config = load_config(args.config)
    report = json.loads(args.report.read_text())
    chain = next(c for c in config.chains if c.chain_id == report['chain_id'])
    rpc = from_config(chain,config)
    try:
        result = await audit(chain,report,args.amount,rpc)
    finally:
        await rpc.close()
    if args.out:
        args.out.parent.mkdir(parents=True,exist_ok=True)
        args.out.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=Path('config/app.yaml'))
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--amount',default='5')
    parser.add_argument('--out',type=Path)
    asyncio.run(main(parser.parse_args()))
