import importlib.util
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from flasharb.models import Token
from test_market import route

spec = importlib.util.spec_from_file_location('pool_impact',Path('scripts/pool-impact-audit.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize('forward', [True,False])
def test_spot_math_normalizes_six_and_eighteen_decimals(forward):
    sqrt = 2**96 * 10**6
    amount, in_dec, out_dec = (10**6,6,18) if forward else (10**18,18,6)
    output = 99*10**out_dec//100
    row = module.impact_numbers(sqrt,amount,output,10000,forward,in_dec,out_dec)
    assert Decimal(row['input_token']) == 1
    assert Decimal(row['spot_output_without_fees_or_impact']) == 1
    assert Decimal(row['spot_output_after_nominal_fee']) == Decimal('0.99')
    assert Decimal(row['shortfall_vs_fee_adjusted_spot_bps']) == 0
    assert Decimal(row['nominal_fee_percent']) == 1


def test_shortfall_separates_nominal_fee_from_quote_impact():
    row = module.impact_numbers(2**96,1_000_000,495_000,10000,True,6,6)
    assert Decimal(row['spot_output_after_nominal_fee']) == Decimal('0.99')
    assert Decimal(row['quoted_output_token']) == Decimal('0.495')
    assert Decimal(row['shortfall_vs_fee_adjusted_spot_bps']) == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_factory', [False,True])
async def test_pool_identity_and_historical_block_are_verified(bad_factory):
    r = route()
    hop = r.hops[0]
    a=Token(address=hop.token_in,symbol='USDC',decimals=6)
    b=Token(address=hop.token_out,symbol='WETH',decimals=18)
    factory,quoter='0x'+'66'*20,'0x'+'77'*20
    venue=SimpleNamespace(router=hop.router,kind=hop.kind,factory=factory,quoter=quoter)
    chain=SimpleNamespace(tokens=[a,b],venues=[venue])
    class RPC:
        calls=[]
        async def contract_call(self,to,signature,types,args,outputs,block):
            self.calls.append((signature,block))
            assert block == 123
            values={
                'token0()':(a.address,), 'token1()':(b.address,), 'fee()':(hop.fee,),
                'factory()':('0x'+'88'*20 if bad_factory else factory,),
                'getPool(address,address,uint24)':(hop.pool,),
                'slot0()':(2**96,0,0,0,0,0,True), 'liquidity()':(500,),
            }
            if signature=='decimals()':
                return (6 if to==a.address else 18,)
            if signature.startswith('quoteExactInputSingle'):
                assert to==quoter and args[0][2]==1_000_000
                return (900_000,2**96-1,1,50000)
            return values[signature]
    rpc=RPC()
    if bad_factory:
        with pytest.raises(ValueError,match='pool identity'):
            await module.inspect_hop(chain,rpc,hop,1_000_000,123)
        assert all('quoteExact' not in call[0] for call in rpc.calls)
    else:
        row=await module.inspect_hop(chain,rpc,hop,1_000_000,123)
        assert row['active_liquidity_raw']=='500'
        assert row['initialized_ticks_crossed']==1


@pytest.mark.asyncio
async def test_changed_saved_block_stops_before_pool_calls():
    class RPC:
        async def check_chain(self):
            pass
        async def call(self,*_):
            return {'hash':'0xdef'}
        def usage_snapshot(self):
            return {'http_attempts':2}
    result=await module.audit(SimpleNamespace(chain_id=137),
        {'chain_id':137,'block_hash_unchanged':True,'block':123,'block_hash':'0xabc'},'5',RPC())
    assert result['status']=='BLOCKED' and result['hops']==[]
    assert not result['broadcast']
