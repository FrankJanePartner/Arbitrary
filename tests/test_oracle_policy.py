from decimal import Decimal
from pathlib import Path

import pytest

from flasharb.config import load_config
from flasharb.market.prices import read_price, prices


def chain(chain_id):
    return next(c for c in load_config(Path("config/app.yaml")).chains if c.chain_id == chain_id)


class Rounds:
    def __init__(self, chain, now, ages, answer=100000000, answered=3):
        self.chain, self.now, self.ages = chain, now, ages
        self.answer, self.answered = answer, answered

    async def contract_call(self, to, signature, *args):
        if signature == "decimals()":
            return (8,)
        updated = self.now - self.ages.get(to.lower(), 0)
        return (3, self.answer, updated, updated, self.answered)


@pytest.mark.asyncio
@pytest.mark.parametrize("chain_id,symbol,age,limit", [
    (1, "WETH", 2842, 3600), (43114, "USDC", 71887, 86400),
])
async def test_verified_vps_rounds_use_feed_limit_not_global_300(chain_id, symbol, age, limit):
    c = chain(chain_id)
    token = next(t for t in c.tokens if t.symbol == symbol)
    assert token.oracle_policy.max_age_seconds == limit
    rpc = Rounds(c, 100000, {token.oracle.lower(): age})
    assert await read_price(rpc, token, 123, 100000, 300) == (Decimal(1), 100000-age)


@pytest.mark.asyncio
@pytest.mark.parametrize("age,accepted", [(3600, True), (3601, False), (-1, False)])
async def test_feed_boundary_and_future_round_rejection(age, accepted):
    from flasharb.market.prices import OracleRoundError
    c = chain(1)
    token = next(t for t in c.tokens if t.symbol == "WETH")
    rpc = Rounds(c, 100000, {token.oracle.lower(): age})
    if accepted:
        await read_price(rpc, token, 123, 100000, 300)
    else:
        with pytest.raises(OracleRoundError) as exc:
            await read_price(rpc, token, 123, 100000, 300)
        assert exc.value.details["max_age_seconds"] == 3600
        assert exc.value.details["age_seconds"] == age
        assert exc.value.details["limit_source"] == "reviewed_feed_policy"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,answered", [(0, 3), (-1, 3), (100000000, 2)])
async def test_extended_freshness_does_not_accept_bad_answers_or_incomplete_rounds(answer, answered):
    from flasharb.market.prices import OracleRoundError
    c = chain(1)
    token = next(t for t in c.tokens if t.symbol == "WETH")
    with pytest.raises(OracleRoundError):
        await read_price(Rounds(c, 100000, {}, answer, answered), token, 123, 100000, 300)


@pytest.mark.asyncio
async def test_mixed_feed_limits_and_cache_expiry_use_each_round_independently():
    from flasharb.market.prices import price_is_fresh, validate_price_point
    c = chain(43114)
    loan = next(t for t in c.tokens if t.loan)
    native = next(t for t in c.tokens if t.address.lower() == c.native_token.lower())
    rpc = Rounds(c, 100000, {loan.oracle.lower(): 71887, native.oracle.lower(): 299})
    point = await prices(c, rpc, loan, 123, 100000, 300)
    assert point.updated_at == 28113  # aggregated timestamp must not drive freshness
    assert price_is_fresh(point, 100000, 300)
    assert price_is_fresh(point, 100001, 300)  # native age exactly 300
    assert not price_is_fresh(point, 100002, 300)
    with pytest.raises(ValueError):
        validate_price_point(point, 100002, 300)


@pytest.mark.asyncio
async def test_profit_uses_upper_native_and_lower_positive_surplus_prices():
    from flasharb.models import Quote, Policy, FeeEstimate
    from flasharb.strategy.economics import evaluate_profit
    from test_market import route
    c = chain(43114)
    loan = next(t for t in c.tokens if t.loan)
    point = await prices(c, Rounds(c, 100000, {}), loan, 123, 100000, 300)
    point.native_usd = Decimal(100)
    point.loan_decimals = 0
    q = Quote(route=route(), block_number=123, amount_in=1000, amount_out=1100, hop_outputs=[])
    fees = FeeEstimate(gas_limit=1, max_fee_per_gas=1, priority_fee=0,
                       max_native_cost=10**16, expected_native_cost=10**16, components={})
    policy = Policy(slippage_bps=0, safety_buffer_usd=0, max_tx_usd=1)
    decision = evaluate_profit(q, 10, fees, point, policy, now=100000)
    assert decision.gas_usd == Decimal("1.02")
    assert decision.expected_net_usd == Decimal("84.48")  # 90*0.95 - 1.02
    assert "transaction_budget" in decision.reasons
    assert "stale_price" not in decision.reasons
    assert decision.valuation["loan_usd_lower"] == "0.95"
    losing = q.model_copy(update={"amount_out": 900})
    loss = evaluate_profit(losing, 10, fees, point, policy, now=100000)
    assert loss.expected_net_usd == Decimal("-116.52")  # -110*1.05 - 1.02


def test_all_configured_loan_and_gas_feeds_have_reviewed_bound_policies():
    config = load_config(Path("config/app.yaml"))
    assert config.policy.price_max_age == 300
    count = 0
    for c in config.chains:
        for t in c.tokens:
            if t.loan or t.address.lower() == c.native_token.lower():
                p = t.oracle_policy
                assert p.chain_id == c.chain_id and p.proxy.lower() == t.oracle.lower()
                assert 0 < p.max_age_seconds <= max(300, p.heartbeat_seconds)
                assert p.sources and p.rationale and p.uncertainty_bps >= 100
                count += 1
    assert count == 12


def test_reviewed_policy_tamper_is_rejected_without_remote_fallback(tmp_path):
    import shutil
    shutil.copytree("config", tmp_path / "config")
    path = tmp_path / "config/oracle-feeds.yaml"
    path.write_text(path.read_text().replace("max_age_seconds: 3600", "max_age_seconds: 86400"))
    with pytest.raises(ValueError, match="registry digest"):
        load_config(tmp_path / "config/app.yaml")


def test_cancellation_valuation_uses_same_upper_bound_as_settlement():
    from flasharb.execution.fees import budget_native_usd
    point_only_cost = Decimal("0.00099") * Decimal("100")
    reserved_cost = Decimal("0.00099") * budget_native_usd({"native_usd": "100", "native_usd_upper": "102"})
    assert point_only_cost < Decimal("0.10") < reserved_cost
    assert reserved_cost == Decimal("0.10098")
    assert budget_native_usd({"native_usd": "100"}) == 100
    assert budget_native_usd({"native_usd": "100", "native_usd_upper": "99"}) == 100


@pytest.mark.asyncio
async def test_price_expiry_blocks_signing_after_nonce_network_wait(tmp_path):
    from flasharb.execution.transactions import TransactionManager
    from flasharb.market.prices import price_is_fresh
    from flasharb.storage.db import Store
    c = chain(43114)
    loan = next(t for t in c.tokens if t.loan)
    point = await prices(c, Rounds(c, 100000, {}), loan, 123, 100000, 300)
    clock = {"now": 100001}

    class RPC:
        async def call(self, method, params):
            if method == "eth_chainId":
                return hex(43114)
            clock["now"] = 100301  # native feed expires during nonce requests
            return "0x0"

    class Signer:
        address = "0x" + "11" * 20
        def sign_transaction(self, tx):
            raise AssertionError("must not sign with expired oracle")

    store = Store(tmp_path / "db")
    manager = TransactionManager(store, RPC(), Signer(), 43114)
    with pytest.raises(ValueError, match="stopped or stale"):
        await manager.submit_transaction(
            "expired", {"chainId": 43114, "nonce": 0}, Decimal("0.01"),
            Decimal(1), Decimal(1), "2026-12-11", {},
            can_submit=lambda: price_is_fresh(point, clock["now"], 300),
        )
    assert store.reserved() == 0
    store.close()


@pytest.mark.asyncio
async def test_missing_timestamp_and_changed_decimals_remain_rejected():
    from flasharb.market.prices import OracleRoundError
    c = chain(1)
    token = next(t for t in c.tokens if t.symbol == "WETH")
    with pytest.raises(OracleRoundError) as error:
        await read_price(Rounds(c, 100000, {token.oracle.lower(): 100000}), token, 1, 100000, 300)
    assert error.value.details["reasons"] == ["missing_timestamp"]

    class RPC(Rounds):
        async def contract_call(self, to, signature, *args):
            return (18,) if signature == "decimals()" else await super().contract_call(to, signature, *args)
    with pytest.raises(OracleRoundError) as error:
        await read_price(RPC(c, 100000, {}), token, 1, 100000, 300)
    assert error.value.details["reasons"] == ["decimals_mismatch"]


@pytest.mark.asyncio
async def test_oracle_status_reports_mixed_limits_without_starting_worker(monkeypatch):
    import asyncio
    import json
    import time
    from typer.testing import CliRunner
    from flasharb import cli
    c = chain(1)
    ages = {t.oracle.lower(): (2842 if t.symbol == "WETH" else 45926) for t in c.tokens}

    class RPC(Rounds):
        async def head(self, *_):
            return {"number": "0x7b"}
        def usage_snapshot(self):
            return {"http_attempts": 0}
        async def close(self):
            pass

    rpc = RPC(c, int(time.time()), ages)
    monkeypatch.setattr(cli, "from_config", lambda *_: rpc)
    def no_worker(*args, **kwargs):
        raise AssertionError("diagnostic must not start a worker")
    monkeypatch.setattr(cli, "Worker", no_worker)
    result = await asyncio.to_thread(CliRunner().invoke, cli.app, ["oracle-status", "--chain", "1"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["status"] == "ORACLE_CHECKS_PASS" and report["broadcast"] is False
    assert sorted(f["max_age_seconds"] for f in report["feeds"]) == [3600, 82800]
    assert rpc.max_attempts == 1 and rpc.session_call_limit == 8
