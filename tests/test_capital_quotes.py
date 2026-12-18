import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from flasharb.market.rpc import RpcQuotaExceeded
from flasharb.models import Quote, Token
from test_market import route

spec = importlib.util.spec_from_file_location('capital_quotes', Path('scripts/capital-quotes.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def assets(r):
    a = Token(address=r.hops[0].token_in, symbol='USDC', decimals=6, loan=True)
    b = Token(address=r.hops[0].token_out, symbol='WETH', decimals=18)
    return {a.address.lower(): a, b.address.lower(): b}


@pytest.mark.parametrize('values', [['NaN'], ['Infinity'], ['-1'], ['0'], ['1001'],
                                    ['0.0000001'], ['1','1'], []])
def test_invalid_or_unrepresentable_amounts_rejected(values):
    with pytest.raises(ValueError):
        module.raw_amounts(values, 6)


def test_small_sizes_have_exact_raw_units():
    assert module.raw_amounts(['1','2','5'], 6) == [1_000_000, 2_000_000, 5_000_000]


class Quotes:
    def __init__(self, mismatch=False, failure=None):
        self.mismatch = mismatch
        self.failure = failure
        self.calls = []

    async def quote_route(self, r, amount, block, detailed=True):
        self.calls.append((amount, block, detailed))
        if detailed and self.failure:
            raise self.failure
        output = amount - 10 + (1 if detailed and self.mismatch else 0)
        return Quote(route=r, amount_in=amount, amount_out=output,
                     block_number=block, hop_outputs=[10**18, output] if detailed else [])


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', [False, True])
async def test_hop_units_and_exact_quote_comparison(mismatch):
    r = route()
    qs = Quotes(mismatch=mismatch)
    row = await module.compare_quote(qs, r, 1_000_000, 123, assets(r))
    assert row['status'] == ('QUOTE_MISMATCH' if mismatch else 'QUOTES_MATCH')
    assert row['execution_eligible'] is None and row['exact_match'] is not mismatch
    assert row['hops'][0]['input'] == '1' and row['hops'][0]['output'] == '1'
    assert row['hops'][1]['input'] == '1'
    assert 'gas' in row['costs_not_deducted']
    assert qs.calls == [(1_000_000,123,False),(1_000_000,123,True)]


@pytest.mark.asyncio
async def test_partial_quote_survives_quota_without_leaking_error():
    r = route()
    row = await module.compare_quote(Quotes(failure=RpcQuotaExceeded('secret-url')),
                                     r, 1_000_000, 123, assets(r))
    assert row['abort_session'] and row['reason'] == 'RpcQuotaExceeded'
    assert row['batched_output_raw'] == '999990'
    assert 'secret-url' not in str(row)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed,quota', [(False,False),(True,False),(False,True)])
async def test_bounded_audit_detects_reorg_and_retains_quota_partial(monkeypatch, changed, quota):
    r = route()
    tokens = list(assets(r).values())
    chain = SimpleNamespace(chain_id=1, name='Ethereum', max_head_age=60, tokens=tokens)
    class RPC:
        async def check_chain(self):
            pass
        async def head(self, *_):
            return {'number':'0x7b', 'hash':'0xabc'}
        async def contract_call(self, address, signature, *args):
            assert signature == 'decimals()'
            return (next(t.decimals for t in tokens if t.address == address),)
        async def call(self, method, args):
            assert method == 'eth_getBlockByNumber' and args == ['0x7b',False]
            return {'hash':'0xdef' if changed else '0xabc'}
        def usage_snapshot(self):
            return {'http_attempts':12}
    async def verify(*_):
        return SimpleNamespace(ok=True)
    async def discover(*_):
        return [object(),object()]
    monkeypatch.setattr(module,'verify_chain',verify)
    monkeypatch.setattr(module,'discover_pools',discover)
    monkeypatch.setattr(module,'find_cycles',lambda *a,**kw: [r])
    monkeypatch.setattr(module,'QuoteService',lambda *a: Quotes(
        failure=RpcQuotaExceeded('do not echo') if quota else None))
    rpc = RPC()
    result = await module.audit(object(),chain,['1','2'],4,0,160,rpc)
    assert result['broadcast'] is False and not result['executor_simulated']
    assert rpc.session_call_limit == 160 and rpc.max_attempts == 1
    assert len(result['routes']) == 1
    if quota:
        assert result['status'] == 'PARTIAL'
        assert len(result['routes'][0]['samples']) == 1
    else:
        assert result['status'] == ('BLOCK_CHANGED_REPEAT_AUDIT' if changed else 'QUOTE_AUDIT_COMPLETED')
        assert len(result['routes'][0]['samples']) == 2


def test_diverse_starts_interleaves_without_losing_routes():
    r = route()
    groups=[]
    for pool,n in [('0x'+'55'*20,4),('0x'+'66'*20,2),('0x'+'77'*20,1)]:
        for i in range(n):
            item=r.model_copy(deep=True)
            item.hops[0].pool=pool
            item.hops[1].pool='0x'+f'{100+i:040x}'
            groups.append(item)
    selected=module.diverse_starts(groups)
    assert len(selected)==len(groups)
    assert {id(r) for r in selected}=={id(r) for r in groups}
    assert len({r.hops[0].pool for r in selected[:3]})==3
    assert module.diverse_starts([])==[]
