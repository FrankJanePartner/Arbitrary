import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from flasharb.config import load_config
from flasharb.models import Quote, Route, Hop, FeeEstimate, SimulationResult
from flasharb.storage.db import Store
from flasharb.worker import Worker


@pytest.mark.asyncio
@pytest.mark.parametrize("expire_before_final", [False, True])
async def test_final_simulation_uses_independent_oracle_expiry(tmp_path, monkeypatch, expire_before_final):
    from flasharb import worker as module
    config = load_config(Path("config/app.yaml"))
    chain = next(c for c in config.chains if c.chain_id == 137)
    chain.operator, chain.executor = "0x" + "11" * 20, "0x" + "22" * 20
    store = Store(tmp_path / "db")
    worker = Worker(config, store, mode="simulate")
    clock = {"now": 1010}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    loan, other = chain.tokens[:2]
    venue = chain.venues[0]
    route = Route(chain_id=137, hops=[
        Hop(kind=venue.kind, router=venue.router, pool="0x" + "33" * 20,
            token_in=loan.address, token_out=other.address, fee=500),
        Hop(kind=venue.kind, router=venue.router, pool="0x" + "44" * 20,
            token_in=other.address, token_out=loan.address, fee=3000),
    ])
    # Deliberately synthetic profitable quotes isolate execution-stage guards.
    quote = Quote(route=route, block_number=100, amount_in=100000000,
                  amount_out=102000000, hop_outputs=[10**18, 102000000])

    class RPC:
        calls = 0
        async def head(self, *_):
            return {"number": "0x64", "hash": "0xabc", "timestamp": hex(clock["now"])}
        async def contract_call(self, to, signature, *args):
            return (8,) if signature == "decimals()" else (3, 100000000, 1005, 1005, 3)
        async def call(self, method, params):
            assert method == "eth_getTransactionCount"
            return "0x0"

    async def verify(*_):
        return SimpleNamespace(ok=True, checks={})
    async def pools(*_):
        return [SimpleNamespace(venue=venue)]
    async def terms(*_):
        return 5, 10**12
    async def size(*args, **kwargs):
        return quote
    class Quotes:
        quotes = 1
        def __init__(self, *args):
            pass
        async def quote_route(self, *args):
            return quote
    simulations = []
    async def simulate(intent, rpc):
        simulations.append(intent.model_copy(deep=True))
        assert intent.deadline <= 1305
        return SimulationResult(ok=True, block_number=100)
    async def fees(*_):
        return FeeEstimate(gas_limit=1, max_fee_per_gas=1000, priority_fee=0,
                           max_native_cost=1000, expected_native_cost=1000, components={})
    emit = worker._emit
    def advance(event, chain, **fields):
        emit(event, chain, **fields)
        if event == "economics" and expire_before_final:
            clock["now"] = 1306

    worker._emit = advance
    worker.load_pools = pools
    monkeypatch.setattr(module, "verify_chain", verify)
    monkeypatch.setattr(module, "verify_deployment", verify)
    monkeypatch.setattr(module, "loan_terms", terms)
    monkeypatch.setattr(module, "find_cycles", lambda *a, **k: [route])
    monkeypatch.setattr(module, "optimize_size", size)
    monkeypatch.setattr(module, "QuoteService", Quotes)
    monkeypatch.setattr(module, "simulate", simulate)
    monkeypatch.setattr(module, "estimate_fees", fees)
    await worker.scan(chain, RPC(), "simulate")
    outcome = json.loads(store.rows("SELECT payload FROM observations")[0]["payload"])
    assert outcome["decision"]["eligible"]
    assert len(simulations) == (1 if expire_before_final else 2)
    if expire_before_final:
        assert outcome["status"] == "rejected"
        assert outcome["oracle_error"]["reasons"] == ["stale"]
        assert outcome["executor_simulation"]["final"] == "not_attempted"
    else:
        assert outcome["status"] == "simulated"
        assert outcome["executor_simulation"] == {"initial": "passed", "final": "passed"}
    store.close()
