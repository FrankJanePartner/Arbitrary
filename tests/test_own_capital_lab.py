import copy
import hashlib
import importlib.util
import json
import time
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest
from eth_abi import decode
from web3 import Web3

from flasharb.config import load_config
from flasharb.market.rpc import RpcError, RpcQuotaExceeded
from flasharb.models import Policy, Pool, PricePoint, Quote
from flasharb.own_capital import discovery, validation
from flasharb.own_capital.discovery import economics_prefilter
from flasharb.own_capital.economics import validate_lab_policy
from flasharb.own_capital.graph import bounded_cycles, refinement_sizes, research_sizes
from flasharb.own_capital.market import ZERO, verify_pool, verify_venue
from flasharb.own_capital.registry import laboratory_chain
from flasharb.own_capital.validation import Deployment, artifact_matches, funding_gate
from test_market import route


@pytest.fixture
def chain():
    return laboratory_chain(load_config(Path("config/app.yaml")).chains[0])


def test_separate_registry_preserves_production_and_adds_reviewed_markets():
    config = load_config(Path("config/app.yaml"))
    for original in config.chains:
        before = original.model_dump()
        expanded = laboratory_chain(original)
        assert original.model_dump() == before
        assert len(expanded.tokens) >= 4
        assert len(expanded.venues) >= 4
        assert not expanded.enabled and expanded.executor is None
        pancake = [v for v in expanded.venues if v.name == "PancakeV3"]
        assert bool(pancake) == (original.chain_id in (8453, 42161))
        if pancake:
            assert pancake[0].fee_tiers == [100, 500, 2500, 10000]
            assert pancake[0].kind == 1
        assert all(not t.loan and t.oracle is None for t in expanded.tokens[len(original.tokens):])


def test_lab_manifest_tampering_rejected(tmp_path, chain):
    raw = Path("config/lab/markets.json").read_bytes()
    (tmp_path / "markets.json").write_bytes(raw + b" ")
    (tmp_path / "registry.lock.json").write_text(json.dumps({"sha256": hashlib.sha256(raw).hexdigest()}))
    with pytest.raises(ValueError, match="integrity"):
        laboratory_chain(chain, tmp_path)


@pytest.mark.parametrize("field,value", [("kind",3), ("sources",[])])
def test_catalog_refuses_unsupported_or_unsourced_venues(tmp_path, chain, field, value):
    registry = json.loads(Path("config/lab/markets.json").read_text())
    registry["chains"][str(chain.chain_id)]["venues"][0][field] = value
    raw = json.dumps(registry).encode()
    (tmp_path / "markets.json").write_bytes(raw)
    (tmp_path / "registry.lock.json").write_text(json.dumps({"sha256":hashlib.sha256(raw).hexdigest()}))
    with pytest.raises(ValueError, match="unsupported"):
        laboratory_chain(chain,tmp_path)


@pytest.mark.parametrize("field,value", [("min_profit_usd","0.249"),
    ("safety_buffer_usd","0.099"), ("max_tx_usd","0.101"),
    ("daily_usd","1.001"), ("global_daily_usd","1.001")])
def test_laboratory_preserves_trial_profit_and_spend_limits(field,value):
    validate_lab_policy(Policy())
    with pytest.raises(ValueError, match="safeguards_weakened"):
        validate_lab_policy(Policy(**{field:value}))


def test_eight_research_sizes_are_exact_and_not_funding_authorization():
    assert research_sizes() == [n * 10**6 for n in (1,5,10,25,50,100,250,500)]
    assert research_sizes(["0.000001"]) == [1]


@pytest.mark.parametrize("values", [["NaN"], ["Infinity"], ["-1"], ["0"], ["501"],
                                    ["0.0000001"], ["1", "1"], [], ["1"]*17])
def test_research_amounts_fail_closed(values):
    with pytest.raises(ValueError):
        research_sizes(values)


def test_refinement_does_not_extrapolate_or_assume_biggest_best():
    assert refinement_sizes([(1, 0), (5, 4)], 5) == []
    assert refinement_sizes([(10, 12), (20, 25), (40, 41)], 40) == [15, 30]
    assert refinement_sizes([(10, 12), (20, 25), (40, 41)], 40, 1) == [15]
    assert refinement_sizes([(10, 12), (20, 25), (40, 41)], 19) == []


def test_graph_two_three_hops_dedup_and_hard_bounds(chain):
    a, b, c = chain.tokens[:3]
    venue = chain.venues[0]
    pools = [Pool(address="0x" + f"{i:040x}", token0=x.address, token1=y.address, venue=venue, fee=500)
             for i, (x, y) in enumerate(((a,b),(a,b),(b,c),(c,a)), 1)]
    routes, stats = bounded_cycles(pools + pools, a.address, chain.chain_id)
    assert {len(r.hops) for r in routes} == {2,3}
    identities = [tuple(h.pool.lower() for h in r.hops) for r in routes]
    assert len(identities) == len(set(identities))
    assert all(len(set(identity)) == len(identity) for identity in identities)
    limited, stats = bounded_cycles(pools, a.address, chain.chain_id, max_routes=1)
    assert len(limited) == 1 and stats["bounded"]
    _, stats = bounded_cycles(pools, a.address, chain.chain_id, max_expansions=1)
    assert stats["expansions"] == 1 and stats["bounded"]


class PoolRPC:
    def __init__(self, venue, a, b, failure=None):
        self.venue, self.a, self.b, self.failure = venue, a, b, failure
        self.pool = "0x" + "77" * 20
        self.block_seen = []

    async def call(self, method, params):
        self.block_seen.append(params[-1])
        return "0x1234"

    async def contract_call(self, to, sig, types, args, outputs, block):
        self.block_seen.append(hex(block))
        if sig.startswith(("getPool", "getPair")):
            return (ZERO if self.failure == "absent" else self.pool,)
        if sig == "token0()":
            return (ZERO if self.failure == "tokens" else self.a.address,)
        if sig == "token1()":
            return (self.b.address,)
        if sig in ("factory()", "factoryV3()"):
            return (ZERO if self.failure == "factory" else self.venue.factory,)
        if sig == "fee()":
            return (3000 if self.failure == "fee" else 500,)
        if sig == "liquidity()":
            return (0 if self.failure == "liquidity" else 10**12,)
        if sig == "slot0()":
            return (2**96, 0, 0, 1, 1, 0, self.failure != "locked")
        if sig == "getReserves()":
            return (0,0,0) if self.failure == "reserves" else (10**10,10**10,100)
        if sig == "balanceOf(address)":
            t = self.a if to == self.a.address else self.b
            return (0 if self.failure == "depth" else 100 * 10**t.decimals,)
        raise AssertionError(sig)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [(None,"verified"), ("absent","pool_absent"),
    ("liquidity","no_active_liquidity_or_locked"), ("locked","no_active_liquidity_or_locked"),
    ("depth","below_token_unit_liquidity_floor")])
async def test_v3_liquidity_identity_and_snapshot(chain, failure, expected):
    a,b = chain.tokens[:2]
    v = next(v for v in chain.venues if v.kind)
    rpc = PoolRPC(v,a,b,failure)
    pool, reason = await verify_pool(v,a,b,500,rpc,123)
    assert reason == expected and bool(pool) == (failure is None)
    assert set(rpc.block_seen) == {"0x7b"}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["tokens", "factory", "fee"])
async def test_manipulated_pool_identity_rejected(chain, failure):
    a,b = chain.tokens[:2]
    v = next(v for v in chain.venues if v.kind)
    with pytest.raises(ValueError, match="mismatch"):
        await verify_pool(v,a,b,500,PoolRPC(v,a,b,failure),123)


@pytest.mark.asyncio
async def test_v2_empty_reserves_and_router_factory_binding(chain):
    a,b = chain.tokens[:2]
    v = next(v for v in chain.venues if not v.kind)
    pool, reason = await verify_pool(v,a,b,0,PoolRPC(v,a,b,"reserves"),123)
    assert pool is None and reason == "empty_reserves"
    with pytest.raises(ValueError, match="venue_factory_mismatch"):
        await verify_venue(v,PoolRPC(v,a,b,"factory"),123)


def test_prefilter_is_only_upper_bound_and_preserves_cost_guards():
    q = Quote(route=route(), block_number=10, amount_in=10**6, amount_out=1_001_000,
              hop_outputs=[])
    price = PricePoint(native_usd=1,loan_usd=1,loan_decimals=6,updated_at=100)
    report = economics_prefilter(q,price,Policy(),100,500)
    assert not report["promising"] and not report["real_gas_estimated"]
    assert report["costs"]["safety_buffer_usd"] == "0.10"
    assert report["costs"]["min_profit_usd"] == "0.25"
    q.amount_out = 2_000_000
    assert economics_prefilter(q,price,Policy(),100,500)["promising"]
    assert not economics_prefilter(q,price,Policy(),401,500)["promising"]


def test_artifact_masks_only_declared_immutables():
    artifact = {"deployedBytecode": {"object": "0x12" + "00"*32 + "34",
        "immutableReferences": {"1": [{"start":1,"length":32}]}}}
    assert artifact_matches("0x12" + "ff"*32 + "34", artifact)
    assert not artifact_matches("0x13" + "ff"*32 + "34", artifact)
    assert not artifact_matches("0x1234", artifact)
    bad = copy.deepcopy(artifact)
    bad["deployedBytecode"]["immutableReferences"]["1"][0]["length"] = 34
    assert not artifact_matches("0x12" + "ff"*32 + "34", bad)


class ValidationRPC:
    def __init__(self, deployment, failure=None):
        self.deployment, self.failure = deployment, failure
        self.head_block = {"number":"0x64", "hash":"0x"+"aa"*32,
            "timestamp":hex(int(time.time())), "baseFeePerGas":"0x1"}
        self.transactions = []
        self.methods = []

    async def check_chain(self, force=False):
        pass

    async def head(self, max_age):
        return self.head_block

    def usage_snapshot(self):
        return {"request_units":len(self.methods)}

    async def call(self, method, params):
        self.methods.append(method)
        if method == "eth_getCode":
            return "0x123456"
        if method == "eth_feeHistory":
            return {"oldestBlock":"0x64", "reward":[["0x1"]]}
        if method == "eth_call":
            if self.failure == "simulation":
                raise RpcError("private provider error must not leak")
            self.transactions.append(params[0])
            assert params[1] == "0x64"
            return "0x"
        if method == "eth_estimateGas":
            if self.failure == "gas":
                raise RpcError("private provider error must not leak")
            return hex(100000)
        if method == "eth_getBalance":
            if self.failure in ("gas_balance", "reserve"):
                return hex(0 if self.failure == "gas_balance" else 10**18)
            return hex(10**19)
        if method == "eth_getBlockByNumber":
            return self.head_block | ({"hash":"0xbb"} if self.failure == "reorg" else {})
        raise AssertionError(method)

    async def contract_call(self, to, sig, types, args, outputs, block):
        assert block == 100
        values = {"funder()":self.deployment.funder, "owner()":self.deployment.funder,
            "pendingOwner()":ZERO, "operator()":self.deployment.operator,
            "merchant()":self.deployment.merchant, "merchantFeeBps()":500,
            "paused()":self.failure == "paused", "tokens(address)":True,
            "routerKind(address)":3, "maxTradeAmount(address)":500*10**6,
            "balanceOf(address)":10**9, "allowance(address,address)":10**9,
            "usedIntents(bytes32)":False}
        if self.failure == "allowance" and sig.startswith("allowance"):
            return (0,)
        return (values[sig],)


@pytest.fixture
def validation_setup(chain, monkeypatch):
    a,b = chain.tokens[:2]
    v = next(v for v in chain.venues if v.kind == 2)
    r = route().model_copy(deep=True)
    r.chain_id = chain.chain_id
    for i,h in enumerate(r.hops):
        h.router = v.router
        h.token_in, h.token_out = (a.address,b.address) if not i else (b.address,a.address)
        h.fee = 500
    d = Deployment(chain_id=chain.chain_id, executor="0x"+"cc"*20,
        codehash=Web3.keccak(hexstr="0x123456").hex(), funder="0x"+"dd"*20,
        operator="0x"+"ee"*20, merchant="0x"+"ff"*20, merchant_fee_bps=500)

    async def noop(*args, **kwargs):
        pass

    async def pool(venue, x, y, fee, rpc, block):
        hop = next(h for h in r.hops if h.token_in == x.address)
        return Pool(address=hop.pool,token0=x.address,token1=y.address,venue=venue,fee=fee), "verified"

    async def conversion(chain, rpc, token, block, now, age):
        return PricePoint(native_usd=1,loan_usd=1,loan_decimals=6,
                          updated_at=now - (301 if rpc.failure == "stale" else 0))

    class Quotes:
        def __init__(self, chain, rpc):
            self.rpc = rpc

        async def quote_route(self, route, amount, block, detailed=True):
            out = amount + 10**6
            if not detailed and self.rpc.failure == "quote":
                out += 1
            return Quote(route=route,amount_in=amount,amount_out=out,block_number=block,
                         hop_outputs=[amount,out] if detailed else [])

    monkeypatch.setattr(validation,"verify_tokens",noop)
    monkeypatch.setattr(validation,"verify_venue",noop)
    monkeypatch.setattr(validation,"verify_pool",pool)
    monkeypatch.setattr(validation,"prices",conversion)
    monkeypatch.setattr(validation,"QuoteService",Quotes)
    candidate = {"route":r.model_dump(mode="json"),"amount_in_raw":"1000000"}
    return d, candidate, {"deployedBytecode":{"object":"0x123456"}}


@pytest.mark.asyncio
async def test_actual_execute_own_calldata_and_positive_validation_still_funding_blocked(chain, validation_setup):
    d,candidate,artifact = validation_setup
    rpc = ValidationRPC(d)
    report = await validation.validate_candidate(chain, Policy(), rpc, candidate, d, artifact)
    assert report["status"] == "VALIDATED", report
    assert report["simulation_positive"] and report["economically_eligible"]
    assert report["snapshot_valid"] and not report["live_ready"]
    assert not report["funding_gate"]["funding_allowed"]
    assert len(rpc.transactions) == 2
    data = bytes.fromhex(rpc.transactions[-1]["data"][2:])
    decoded = decode(["bytes32","address","uint256","(uint8,address,address,address,uint24,uint256)[]","uint256","uint256"], data[4:])
    assert decoded[4] > 350000  # customer minimum includes costs and configured profit
    assert all(h[5] > 0 for h in decoded[3])
    assert all(not method.startswith(("eth_send", "personal_", "anvil_")) for method in rpc.methods)
    assert "eth_gasPrice" not in rpc.methods  # fees derived from the pinned block


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason", [("paused","executor_paused"),
    ("allowance","insufficient_actual_balance_or_allowance"), ("quote","detailed_quote_mismatch"),
    ("gas","RpcError"), ("simulation","RpcError"), ("reorg","canonical_block_changed"),
    ("stale","stale_price"), ("gas_balance","operator_gas_balance_insufficient"),
    ("reserve","operator_native_reserve_insufficient")])
async def test_candidate_guards_fail_closed(chain, validation_setup, failure, reason):
    d,candidate,artifact = validation_setup
    report = await validation.validate_candidate(chain, Policy(), ValidationRPC(d,failure), candidate,d,artifact)
    assert not report["economically_eligible"] and not report["live_ready"]
    assert reason in report["reasons"], report
    assert "private" not in json.dumps(report)


def test_funding_gate_never_promotes_quotes_or_synthetic_replays():
    for result in ({}, {"quote_positive":True}, {"simulation_positive":True},
                   {"economically_eligible":True,"snapshot_valid":True,"fee_model":"op"}):
        gate = funding_gate(result)
        assert not gate["live_ready"] and not gate["funding_allowed"]
        assert "no_approved_principal" in gate["blockers"]


@pytest.mark.asyncio
async def test_discovery_quota_stop_preserves_route_outcome_but_not_snapshot(chain, monkeypatch):
    d = Deployment(chain_id=chain.chain_id,executor="0x"+"cc"*20,codehash="0x00",
        funder="0x"+"dd"*20,operator="0x"+"ee"*20,merchant=ZERO,merchant_fee_bps=0)
    rpc = ValidationRPC(d)
    rpc.session_call_limit = 300
    async def noop(*args, **kwargs):
        pass
    async def quota(*args, **kwargs):
        raise RpcQuotaExceeded("cap")
    monkeypatch.setattr(discovery,"verify_tokens",noop)
    monkeypatch.setattr(discovery,"verify_venue",noop)
    monkeypatch.setattr(discovery,"verify_pool",quota)
    report = await discovery.discover(chain,Policy(),rpc,sizes=["1"],pool_checks=1)
    assert report["status"] == "PARTIAL" and not report["snapshot_valid"]
    assert report["pool_outcomes"][0]["outcome"] == "BUDGET_STOP"
    assert report["summary"]["economically_eligible"] == 0


@pytest.mark.asyncio
async def test_validation_cannot_expire_during_final_rpc_reads(chain, validation_setup, monkeypatch):
    d, candidate, artifact = validation_setup
    rpc = ValidationRPC(d)
    rpc.head_block["timestamp"] = hex(1000)
    clock = iter((1000,1031))
    monkeypatch.setattr(validation, "time", SimpleNamespace(time=lambda: next(clock)))
    report = await validation.validate_candidate(chain,Policy(),rpc,candidate,d,artifact)
    assert "execution_deadline_expired" in report["reasons"]
    assert not report["economically_eligible"] and not report["snapshot_valid"]


@pytest.mark.asyncio
async def test_global_rpc_cap_charges_calls_even_if_optional_validation_setup_fails(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("lab_cli", "scripts/own-capital-lab.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    made = []

    class Client:
        units = 0
        def usage_snapshot(self):
            return {"request_units":self.units}
        async def close(self):
            pass

    def client(*args):
        rpc = Client()
        made.append(rpc)
        return rpc

    async def scan(chain, policy, rpc, **kwargs):
        rpc.units += 20
        return {"snapshot_valid":True,"routes":[],"chain_id":chain.chain_id}

    monkeypatch.setattr(module,"from_config",client)
    monkeypatch.setattr(module,"discover",scan)
    bad = tmp_path / "bad-deployment.json"
    bad.write_text("invalid-json")
    args = Namespace(command="discover",config=Path("config/app.yaml"),out=tmp_path / "out",
        chains=[8453,42161],amounts=["1"],rpc_limit=20,total_rpc_limit=20,
        pool_checks=1,routes=1,pool_offset=0,batch_reads=False,refine=0,
        deployment=bad,validate_candidates=1)
    await module.main(args)
    assert len(made) == 1
    assert '"status": "GLOBAL_BUDGET_STOP"' in capsys.readouterr().out
    evidence = json.loads(next((tmp_path / "out").glob("*.json")).read_text())
    assert evidence["status"] == "PARTIAL_VALIDATION"
    assert evidence["routes"] == [] and evidence["snapshot_valid"]
    assert evidence["rpc_usage"]["request_units"] == 20


@pytest.mark.asyncio
async def test_router02_factory_getter_is_inherited_factory_not_constructor_parameter(chain):
    a,b = chain.tokens[:2]
    venue = next(v for v in chain.venues if v.kind == 2)
    class RPC(PoolRPC):
        async def contract_call(self, to, sig, types, args, outputs, block):
            assert sig == "factory()"
            return await super().contract_call(to,sig,types,args,outputs,block)
    await verify_venue(venue,RPC(venue,a,b),123)
