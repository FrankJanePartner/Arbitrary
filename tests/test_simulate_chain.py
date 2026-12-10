import runpy
from pathlib import Path

import pytest

from flasharb.config import load_config
from flasharb.storage.db import Store


@pytest.mark.asyncio
@pytest.mark.parametrize("quota_abort", [False, True])
async def test_simulation_helper_uses_temporary_state_and_no_signer(tmp_path, monkeypatch, quota_abort):
    scope = runpy.run_path("scripts/simulate-chain.py")
    main = scope["main"]
    config = load_config(Path("config/app.yaml"))
    config.data_dir = str(tmp_path / "production")
    production = Store(Path(config.data_dir) / "arbitrary.db")
    production.set_state("mode", "live")
    production.set_state("paused", False)
    called = []

    class RPC:
        def usage_snapshot(self):
            return {"http_attempts": 0}
        async def close(self):
            called.append("closed")

    class Worker:
        def __init__(self, app, store, signer=None, mode="observe"):
            assert signer is None and mode == "simulate"
            assert store.path != production.path
            self.store = store
            self._route_cursor = {}
        async def reconcile(self, chain, rpc):
            called.append("reconcile")
        async def scan(self, chain, rpc, mode):
            assert mode == "simulate" and rpc.max_attempts == 1
            assert rpc.session_call_limit == 120
            self.store.set_state("mode", "simulate")
            self.store.set_state("paused", True)
            called.append("scan")
            if quota_abort:
                from flasharb.market.rpc import RpcQuotaExceeded
                self.store.observation(137, 100, {"status": "rejected", "reasons": ["quota_exhausted"]})
                raise RpcQuotaExceeded("RPC session request limit reached")

    monkeypatch.setitem(main.__globals__, "load_config", lambda _: config)
    monkeypatch.setitem(main.__globals__, "from_config", lambda chain, app: RPC())
    monkeypatch.setitem(main.__globals__, "Worker", Worker)
    result = await main(137, 120, None)
    assert result["broadcast"] is False
    assert result["status"] == ("BLOCKED" if quota_abort else "SCAN_COMPLETED")
    if quota_abort:
        assert len(result["route_outcomes"]) == 1
        assert result["decisions"][0]["economics"]["reason"] == "quota_exhausted"
    assert called == ["reconcile", "scan", "closed"]
    assert production.get_state("mode") == "live"
    assert production.get_state("paused") is False
    production.close()


def test_route_results_explain_unevaluated_economics_without_null_decisions(tmp_path):
    scope = runpy.run_path("scripts/simulate-chain.py")
    store = Store(tmp_path / "db")
    store.observation(137, 1, {
        "route_id": "r", "route_label": "USDC -> WPOL -> USDC", "status": "rejected",
        "stage": "price_validation", "reasons": ["stale_or_invalid_oracle_round"],
        "executor_simulation": {"initial": "not_attempted", "final": "not_attempted"},
    })
    report = scope["route_results"](store, 137)
    assert report["decisions"][0]["economics"]["reason"] == "stale_or_invalid_oracle_round"
    assert report["executor_simulation_routes"] == report["positive_net_routes"] == 0
    assert all(row is not None for row in report["decisions"])
    store.close()
