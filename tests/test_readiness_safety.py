import json
from pathlib import Path

import httpx
import pytest

from flasharb.config import load_config
from flasharb.storage.db import Store


def test_status_reports_stopped_despite_persisted_live_state(tmp_path):
    from flasharb.runtime import worker_status, WorkerLock

    store = Store(tmp_path / "db")
    store.set_state("mode", "live")
    store.set_state("worker", "running")
    assert worker_status(store)["running"] is False
    assert worker_status(store)["effective_mode"] == "stopped"
    with WorkerLock(store.path.resolve().with_suffix(".worker.lock")):
        assert worker_status(store)["running"] is True
        assert worker_status(store)["effective_mode"] == "live"
    assert worker_status(store)["running"] is False
    assert store.get_state("mode") == "live"
    store.close()


@pytest.mark.asyncio
async def test_provider_daily_quota_stops_without_retries_and_survives_restart(tmp_path):
    from flasharb.market.rpc import RpcClient, RpcProviderQuotaExceeded

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"error": {
            "code": -32005, "message": "Daily request limit exceeded https://secret/key"}})

    store = Store(tmp_path / "db")
    for _ in range(2):
        rpc = RpcClient("https://private.test/key", 137, store=store,
                        transport=httpx.MockTransport(respond))
        with pytest.raises(RpcProviderQuotaExceeded) as exc:
            await rpc.call("eth_chainId", [])
        assert "secret" not in str(exc.value) and "https" not in str(exc.value)
        await rpc.close()
    assert len(requests) == 1
    store.close()


def test_late_throttle_cannot_shorten_another_clients_quota_cooldown(tmp_path):
    from flasharb.market.rpc import RpcClient
    import time

    store = Store(tmp_path / "db")
    first = RpcClient("https://private.test", 137, store=store)
    second = RpcClient("https://private.test", 137, store=store)
    first._cooldown(3600, quota=True)
    until = store.get_state("rpc-cooldown:137")["until"]
    second._cooldown(1)
    state = store.get_state("rpc-cooldown:137")
    assert state["until"] >= until > time.time() + 3590
    assert state["quota"] is True
    # Close the independent HTTP clients; they made no requests.
    import asyncio
    asyncio.run(first.close())
    asyncio.run(second.close())
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429])
async def test_http_provider_credit_exhaustion_is_not_retried(status):
    from flasharb.market.rpc import RpcClient, RpcProviderQuotaExceeded

    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(status, json={"error": {
            "code": -32005, "message": "Monthly credit quota exceeded"}})))
    with pytest.raises(RpcProviderQuotaExceeded):
        await rpc.call("eth_chainId", [])
    assert rpc.calls == 1
    await rpc.close()


@pytest.mark.asyncio
async def test_provider_error_code_cannot_echo_credentials():
    from flasharb.market.rpc import RpcClient, RpcError

    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"error": {
            "code": "https://secret/key", "message": "invalid"}})))
    with pytest.raises(RpcError) as exc:
        await rpc.call("eth_chainId", [])
    assert "secret" not in str(exc.value)
    await rpc.close()


@pytest.mark.asyncio
async def test_session_budget_limits_diagnostics_without_lowering_daily_quota():
    from flasharb.market.rpc import RpcClient, RpcQuotaExceeded

    rpc = RpcClient("https://private.test", 1, rps=1000, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"result": "0x1"})))
    rpc.session_call_limit = 1
    await rpc.call("eth_chainId", [])
    with pytest.raises(RpcQuotaExceeded, match="session"):
        await rpc.call("eth_chainId", [])
    assert rpc.calls == 1 and rpc.daily_calls == 10000
    await rpc.close()


@pytest.mark.asyncio
async def test_long_retry_after_returns_promptly_and_preserves_cooldown():
    from flasharb.market.rpc import RpcClient, RpcRateLimited

    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(429, headers={"Retry-After": "86400"})))
    import asyncio
    with pytest.raises(RpcRateLimited) as exc:
        await asyncio.wait_for(rpc.call("eth_chainId", []), timeout=0.5)
    assert exc.value.retry_after >= 86399
    assert rpc.calls == 1
    await rpc.close()


@pytest.mark.asyncio
async def test_wrong_chain_probe_never_reads_balance(monkeypatch):
    from flasharb import cli
    from typer.testing import CliRunner
    from flasharb.market.rpc import RpcClient

    methods = []
    def respond(request):
        methods.append(json.loads(request.content)["method"])
        return httpx.Response(200, json={"result": "0x89"})
    monkeypatch.setattr(cli, "from_config", lambda *_: RpcClient(
        "https://private.test", 1, transport=httpx.MockTransport(respond)))
    # Typer invokes asyncio.run, so run its synchronous command outside this loop.
    import asyncio
    result = await asyncio.to_thread(CliRunner().invoke, cli.app, ["rpc-probe", "--chain", "1"])
    assert '"status": "BLOCKED"' in result.output
    assert "wrong chain_id" in result.output
    assert methods == ["eth_chainId"]


@pytest.mark.asyncio
async def test_worker_preserves_last_successful_head_and_safe_rejection(tmp_path):
    from flasharb.worker import Worker
    from flasharb.market.rpc import RpcError

    app = load_config(Path("config/app.yaml"))
    store = Store(tmp_path / "db")
    worker = Worker(app, store)
    chain = app.chains[0]
    store.set_state("health:1", {"status": "idle", "block": 123, "time": 100})

    async def fail(*_):
        raise RpcError("eth_call RPC provider rejected request (HTTP 403)")

    worker.tick = fail
    await worker.safe_tick(chain, object())
    assert store.get_state("health:1")["block"] == 123
    worker._emit("opportunity_rejected", chain, reasons=["no_closed_routes"])
    assert store.get_state("last_rejection:1")["reasons"] == ["no_closed_routes"]
    store.close()


def test_rpc_probe_requires_one_chain_and_does_not_accept_unknown_chain():
    from typer.testing import CliRunner
    from flasharb.cli import app

    runner = CliRunner()
    assert runner.invoke(app, ["rpc-probe"]).exit_code != 0
    result = runner.invoke(app, ["rpc-probe", "--chain", "56"])
    assert result.exit_code != 0
    assert "Unknown chain ID" in result.output


def test_min_profit_cli_preserves_caps_and_pauses(tmp_path):
    from typer.testing import CliRunner
    from flasharb.cli import app
    import shutil

    shutil.copytree("config", tmp_path / "config")
    cfg = tmp_path / "config/app.yaml"
    cfg.write_text(cfg.read_text().replace("data_dir: data", f"data_dir: {tmp_path}/data"))
    result = CliRunner().invoke(app, ["set-min-profit", "0.05", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    store = Store(tmp_path / "data/arbitrary.db")
    policy = store.get_state("policy")
    assert policy["min_profit_usd"] == "0.05"
    assert policy["max_tx_usd"] == "0.10"
    assert policy["daily_usd"] == policy["global_daily_usd"] == "1"
    assert store.get_state("paused") is True
    before = json.dumps(policy)
    assert CliRunner().invoke(app, ["set-min-profit", "-1", "--config", str(cfg)]).exit_code != 0
    assert json.dumps(store.get_state("policy")) == before
    store.close()


@pytest.mark.asyncio
async def test_pinned_contract_reads_are_cached_but_latest_reads_are_fresh():
    from eth_abi import encode
    from flasharb.market.rpc import RpcClient

    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"result": "0x" + encode(["uint8"], [6]).hex()})

    rpc = RpcClient("https://private.test", 1, rps=1000,
                    transport=httpx.MockTransport(respond))
    args = ("0x" + "11" * 20, "decimals()", [], [], ["uint8"])
    assert await rpc.contract_call(*args, 100) == (6,)
    assert await rpc.contract_call(*args, 100) == (6,)
    await rpc.contract_call(*args, 101)
    await rpc.contract_call(*args)
    await rpc.contract_call(*args)
    assert len(requests) == 4
    assert rpc.usage_snapshot()["cached_reads"] == 1
    await rpc.close()


@pytest.mark.asyncio
async def test_new_head_hash_invalidates_cached_block_reads():
    import time
    from eth_abi import encode
    from flasharb.market.rpc import RpcClient

    state = {"hash": "0xaaa", "value": 6}
    def respond(request):
        method = json.loads(request.content)["method"]
        result = ("0x1" if method == "eth_chainId" else
                  {"number": "0x64", "timestamp": hex(int(time.time())), "hash": state["hash"]}
                  if method == "eth_getBlockByNumber" else
                  "0x" + encode(["uint8"], [state["value"]]).hex())
        return httpx.Response(200, json={"result": result})
    rpc = RpcClient("https://private.test", 1, rps=1000,
                    transport=httpx.MockTransport(respond))
    args = ("0x" + "11" * 20, "decimals()", [], [], ["uint8"], 100)
    await rpc.head()
    assert await rpc.contract_call(*args) == (6,)
    state.update(hash="0xbbb", value=18)
    await rpc.head()
    assert await rpc.contract_call(*args) == (18,)
    await rpc.close()


def test_safe_rejection_explains_known_failures_without_echoing_arbitrary_text():
    from flasharb.worker import rejection_reason

    assert rejection_reason(ValueError("insufficient flash liquidity")) == "insufficient_flash_liquidity"
    assert rejection_reason(ValueError("https://secret/key")) == "ValueError"


def test_dashboard_shows_stopped_worker_and_historical_activity(tmp_path):
    from fastapi.testclient import TestClient
    from flasharb.web.app import create_app
    from flasharb.web.auth import password_hash
    import re

    cfg = load_config(Path("config/app.yaml"))
    store = Store(tmp_path / "db")
    store.set_state("mode", "live")
    store.set_state("last_head:1", {"block": 123, "time": 100})
    store.set_state("last_scan:1", {"pools": 3, "routes_considered": 2, "quotes": 4})
    with TestClient(create_app(cfg, store, password_hash("long-test-password"),
                               launch_worker=False)) as client:
        page = client.get("/login")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        result = client.post("/login", data={"csrf": csrf, "password": "long-test-password"})
        assert "Worker: stopped" in result.text
        assert "Last successful block: 123" in result.text
        assert "Quotes: 4" in result.text
        assert "Stored mode: live" in result.text
    store.close()
