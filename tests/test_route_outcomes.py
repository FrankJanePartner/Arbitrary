import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from flasharb.config import load_config
from flasharb.models import Quote, Route, Hop
from flasharb.storage.db import Store
from flasharb.worker import Worker


@pytest.mark.asyncio
@pytest.mark.parametrize("stale,quota", [(False, False), (True, False), (False, True)])
async def test_route_keeps_quote_and_terminal_reason_when_oracle_validation_fails(
    tmp_path, monkeypatch, stale, quota
):
    import json
    from flasharb import worker as module

    config = load_config(Path("config/app.yaml"))
    chain = next(c for c in config.chains if c.chain_id == 137)
    store = Store(tmp_path / "db")
    worker = Worker(config, store, mode="simulate")
    clock = {"now": 1000}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    loan, other = chain.tokens[:2]
    venue = chain.venues[0]
    route = Route(chain_id=137, hops=[
        Hop(kind=venue.kind, router=venue.router, pool="0x" + "11" * 20,
            token_in=loan.address, token_out=other.address, fee=500),
        Hop(kind=venue.kind, router=venue.router, pool="0x" + "22" * 20,
            token_in=other.address, token_out=loan.address, fee=3000),
    ])

    class RPC:
        calls = 0
        async def head(self, *_):
            return {"number": "0x64", "hash": "0xabc", "timestamp": hex(clock["now"])}
        async def contract_call(self, to, signature, *args):
            if quota:
                from flasharb.market.rpc import RpcQuotaExceeded
                raise RpcQuotaExceeded("RPC session request limit reached")
            if signature == "decimals()":
                return (8,)
            updated = 600 if stale else 1005
            return (3, 100000000, updated, updated, 3)

    async def verify(*_):
        return SimpleNamespace(ok=True, checks={})
    async def pools(*_):
        return [SimpleNamespace(venue=venue)]
    async def terms(*_):
        return 5, 10**12
    async def quote(*args, **kwargs):
        # Discovery/quoting takes time; a round can be newer than scan-start time.
        clock["now"] = 1010
        return Quote(route=route, block_number=100, amount_in=100000000,
                     amount_out=99000000, hop_outputs=[])

    worker.load_pools = pools
    monkeypatch.setattr(module, "verify_chain", verify)
    monkeypatch.setattr(module, "verify_deployment", verify)
    monkeypatch.setattr(module, "loan_terms", terms)
    monkeypatch.setattr(module, "find_cycles", lambda *a, **k: [route])
    monkeypatch.setattr(module, "optimize_size", quote)
    if quota:
        from flasharb.market.rpc import RpcQuotaExceeded
        with pytest.raises(RpcQuotaExceeded):
            await worker.scan(chain, RPC(), "simulate")
    else:
        await worker.scan(chain, RPC(), "simulate")
    raw_quote = store.get_state("last_quote:137")
    assert raw_quote is not None and raw_quote["amount_out"] == "99000000"
    rows = store.rows("SELECT payload FROM observations")
    assert len(rows) == 1
    outcome = json.loads(rows[0]["payload"])
    assert outcome["route"] == route.model_dump()
    assert outcome["status"] == "rejected"
    if quota:
        assert outcome["reasons"] == ["RPC session request limit reached"]
    elif stale:
        assert outcome["reasons"] == ["stale_or_invalid_oracle_round"]
        assert "stale" in outcome["oracle_error"]["reasons"]
    else:
        assert outcome["reasons"] == ["gross_does_not_cover_flash_loan_fee"]
    assert outcome["amount_out"] == "99000000"
    assert outcome["executor_simulation"]["initial"] == "not_attempted"
    store.close()
