from pathlib import Path

import pytest

from flasharb.config import load_config
from flasharb.market.quotes import QuoteService
from flasharb.models import Hop,Route
from flasharb.own_capital.market import verify_pool,verify_venue,AERO_FACTORY
from flasharb.own_capital.registry import laboratory_chain
from test_own_capital_lab import PoolRPC


@pytest.fixture
def aero():
    chain=laboratory_chain(next(c for c in load_config(Path("config/app.yaml")).chains if c.chain_id==8453))
    venue=next(v for v in chain.venues if v.kind==3)
    a,b=chain.tokens[:2]
    hops=[Hop(kind=3,router=venue.router,pool="0x"+f"{i:040x}",token_in=x.address,
        token_out=y.address,fee=i-1) for i,(x,y) in enumerate(((a,b),(b,a)),1)]
    return chain,venue,a,b,Route(chain_id=8453,hops=hops)


@pytest.mark.asyncio
async def test_classic_quote_uses_explicit_factory_and_bool_path(aero):
    chain,venue,a,b,route=aero
    class RPC:
        async def contract_call(self,to,sig,types,args,outputs,block):
            assert to==venue.router and block==100
            assert sig=="getAmountsOut(uint256,(address,address,bool,address)[])"
            assert types==["uint256","(address,address,bool,address)[]"]
            amount,path=args
            assert all(type(h[2]) is bool and h[3].lower()==AERO_FACTORY for h in path)
            return ([amount]+[amount+500*i for i in range(1,len(path)+1)],)
    q=QuoteService(chain,RPC())
    batched=await q.quote_route(route,1_000_000,100,detailed=False)
    detailed=await q.quote_route(route,1_000_000,100,detailed=True)
    assert batched.amount_out==detailed.amount_out==1_001_000
    assert detailed.hop_outputs==[1_000_500,1_001_000]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid",["zero","shape","input","selector"])
async def test_classic_quote_rejects_zero_malformed_and_invalid_selector(aero,invalid):
    chain,venue,a,b,route=aero
    if invalid=="selector":
        route.hops[0].fee=2
    class RPC:
        async def contract_call(self,*args):
            values={"zero":[1_000_000,100,0],"shape":[1_000_000],"input":[2,3,4]}
            return (values.get(invalid,[]),)
    with pytest.raises(ValueError):
        await QuoteService(chain,RPC()).quote_route(route,1_000_000,100,detailed=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad",[None,"stable","membership","paused"])
async def test_classic_pool_identity_and_pause(aero,bad):
    chain,venue,a,b,route=aero
    class RPC(PoolRPC):
        async def contract_call(self,to,sig,types,args,outputs,block):
            if sig=="defaultFactory()":
                return (venue.factory,)
            if sig=="isPaused()":
                return (bad=="paused",)
            if sig=="stable()":
                return (bad=="stable",)
            if sig=="isPool(address)":
                return (bad!="membership",)
            assert sig not in ("fee()","slot0()","liquidity()")
            if sig=="getPool(address,address,bool)":
                assert types[-1]=="bool" and args[-1] is False
            if sig=="getReserves()":
                assert outputs==["uint256"]*3
            return await super().contract_call(to,sig,types,args,outputs,block)
    rpc=RPC(venue,a,b)
    await verify_venue(venue,rpc,100)
    if bad in ("stable","membership"):
        with pytest.raises(ValueError,match="identity"):
            await verify_pool(venue,a,b,0,rpc,100)
    else:
        pool,reason=await verify_pool(venue,a,b,0,rpc,100)
        assert bool(pool)==(bad is None)
        assert reason==("verified" if bad is None else "factory_paused")
