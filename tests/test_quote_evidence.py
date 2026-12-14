from decimal import Decimal
from types import SimpleNamespace

import pytest

from flasharb.market.quotes import QuoteService, quote_evidence
from flasharb.models import Hop, Quote, Route, Token


def address(n):
    return '0x' + f'{n:040x}'


def setup():
    venues = [SimpleNamespace(router=address(10), quoter=address(11), kind=2),
              SimpleNamespace(router=address(20), quoter=None, kind=0)]
    route = Route(chain_id=137, hops=[
        Hop(kind=2, router=address(10), pool=address(30), token_in=address(1),
            token_out=address(2), fee=500),
        Hop(kind=0, router=address(20), pool=address(31), token_in=address(2),
            token_out=address(1)),
    ])
    return SimpleNamespace(venues=venues), route


class RPC:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def contract_call(self, to, signature, types, args, outputs, block):
        self.calls.append((to, signature, args, block))
        if self.fail:
            raise ValueError('temporary failure')
        if signature.startswith('quoteExactInputSingle'):
            return (args[0][2] * 10**12, 0, 0, 0)
        if signature.startswith('quoteExactInput('):
            return (args[1] * 10**12, [], [], 1)
        return ([args[0], args[0] // 10**12 - 1],)


@pytest.mark.asyncio
async def test_shared_search_prefix_avoids_rpc_but_distinct_suffix_is_quoted():
    config, route = setup()
    rpc = RPC()
    qs = QuoteService(config, rpc)
    first = await qs.quote_route(route, 100_000_000, 123, detailed=False)
    other = route.model_copy(deep=True)
    other.hops[1].pool = address(32)
    second = await qs.quote_route(other, 100_000_000, 123, detailed=False)
    assert first.amount_out == second.amount_out == 99_999_999
    assert len(rpc.calls) == 3
    assert qs.segment_cache_hits == 1


@pytest.mark.asyncio
async def test_search_cache_never_replaces_fresh_detailed_quote():
    config, route = setup()
    rpc = RPC()
    qs = QuoteService(config, rpc)
    a = await qs.quote_route(route, 100_000_000, 123, detailed=False)
    b = await qs.quote_route(route, 100_000_000, 123)
    c = await qs.quote_route(route, 100_000_000, 123)
    assert a.amount_out == b.amount_out == c.amount_out
    assert b.hop_outputs == [100_000_000 * 10**12, 99_999_999]
    assert len(rpc.calls) == 6
    assert qs.segment_cache_hits == 0


@pytest.mark.asyncio
async def test_search_cache_separates_amount_block_fee_and_service():
    config, route = setup()
    rpc = RPC()
    qs = QuoteService(config, rpc)
    await qs.quote_route(route, 100, 123, detailed=False)
    await qs.quote_route(route, 101, 123, detailed=False)
    await qs.quote_route(route, 100, 124, detailed=False)
    route.hops[0].fee = 3000
    await qs.quote_route(route, 100, 123, detailed=False)
    assert sum('quoteExactInput(' in c[1] for c in rpc.calls) == 4
    await QuoteService(config, rpc).quote_route(route, 100, 123, detailed=False)
    assert sum('quoteExactInput(' in c[1] for c in rpc.calls) == 5


@pytest.mark.asyncio
async def test_moving_block_tags_are_never_cached_and_failures_are_retried():
    config, route = setup()
    rpc = RPC()
    qs = QuoteService(config, rpc)
    for _ in range(2):
        await qs._search_segment(config.venues[0], route.hops[:1], 100, 'latest')
    assert len(rpc.calls) == 2 and qs.segment_cache_hits == 0
    rpc.fail = True
    with pytest.raises(ValueError):
        await qs.quote_route(route, 100, 123, detailed=False)
    rpc.fail = False
    await qs.quote_route(route, 100, 123, detailed=False)
    assert len(rpc.calls) == 5


@pytest.mark.parametrize('decimals', [6, 18])
def test_evidence_uses_starting_asset_units_and_does_not_claim_net_profit(decimals):
    _, route = setup()
    scale = 10**decimals
    quote = Quote(route=route, block_number=123, amount_in=100*scale,
                  amount_out=99*scale, hop_outputs=[])
    token = Token(address=address(1), symbol='USD', decimals=decimals)
    row = quote_evidence(quote, token, 5)
    assert Decimal(row['input_token']) == 100
    assert Decimal(row['output_token']) == 99
    assert Decimal(row['return_bps']) == -100
    assert Decimal(row['flash_loan_fee_token']) == Decimal('0.05')
    assert Decimal(row['own_capital_surplus_before_other_costs_token']) == -1
    assert Decimal(row['flash_surplus_before_other_costs_token']) == Decimal('-1.05')
    assert row['execution_eligible'] is None
    assert 'gas' in row['costs_not_deducted']


def test_own_capital_removes_only_premium_and_premium_rounds_up():
    _, route = setup()
    quote = Quote(route=route, block_number=123, amount_in=100_000_001,
                  amount_out=100_100_001, hop_outputs=[])
    row = quote_evidence(quote, Token(address=address(1), symbol='USDC', decimals=6), 5)
    own = Decimal(row['own_capital_surplus_before_other_costs_token'])
    flash = Decimal(row['flash_surplus_before_other_costs_token'])
    assert own == Decimal('0.1')
    assert own - flash == Decimal('0.050001')
    assert row['execution_eligible'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_second', [False, True])
async def test_worker_retains_size_evidence_after_rejection_or_later_quote_failure(
    tmp_path, monkeypatch, fail_second
):
    import json
    from pathlib import Path
    from flasharb import worker as module
    from flasharb.config import load_config
    from flasharb.storage.db import Store

    config = load_config(Path('config/app.yaml'))
    chain = next(c for c in config.chains if c.chain_id == 137)
    loan, other = chain.tokens[:2]
    venue = chain.venues[0]
    route = Route(chain_id=137, hops=[
        Hop(kind=venue.kind, router=venue.router, pool=address(30),
            token_in=loan.address, token_out=other.address, fee=500),
        Hop(kind=venue.kind, router=venue.router, pool=address(31),
            token_in=other.address, token_out=loan.address, fee=3000),
    ])
    config.policy.min_loan = 50_000_000
    config.policy.max_loan = 100_000_000

    class ChainRPC:
        calls = 0
        async def head(self, *_):
            return {'number': '0x7b', 'hash': '0xabc', 'timestamp': '0x3e8'}

    async def verify(*_):
        return SimpleNamespace(ok=True, checks={})

    async def pools(*_):
        return [SimpleNamespace(venue=venue)]

    async def terms(*_):
        return 5, 100_000_000

    async def quote(self, route, amount, block, detailed=True):
        if fail_second and amount == 100_000_000:
            raise ValueError('zero quote')
        return Quote(route=route, block_number=block, amount_in=amount,
                     amount_out=amount - 1, hop_outputs=[])

    monkeypatch.setattr(module.time, 'time', lambda: 1000)
    monkeypatch.setattr(module, 'verify_chain', verify)
    monkeypatch.setattr(module, 'find_cycles', lambda *a, **kw: [route])
    monkeypatch.setattr(module, 'loan_terms', terms)
    monkeypatch.setattr(module.QuoteService, 'quote_route', quote)
    with_store = Store(tmp_path / 'db')
    try:
        worker = module.Worker(config, with_store, mode='observe')
        worker.load_pools = pools
        await worker.scan(chain, ChainRPC(), 'observe')
        row = json.loads(with_store.rows('SELECT payload FROM observations')[0]['payload'])
        assert [q['input_token'] for q in row['size_quotes']] == (
            ['50'] if fail_second else ['50', '100'])
        assert all(q['execution_eligible'] is None for q in row['size_quotes'])
        assert row['executor_simulation']['initial'] == 'not_attempted'
        assert row['status'] == ('rejected' if fail_second else 'observed')
    finally:
        with_store.close()
