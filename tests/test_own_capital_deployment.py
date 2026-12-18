import hashlib
import json

import pytest
from eth_abi import decode

from flasharb.own_capital.deployment import (
    load_artifact, prepare, cost_and_funding, estimate_creation, verify_runtime,
)
from flasharb.own_capital.validation import Deployment
from web3 import Web3


F, OPERATOR, M, E, T, R = ["0x" + str(n) * 40 for n in range(1, 7)]


def artifact():
    return {"abi": [{"type": "constructor", "inputs": [
        {"type": t} for t in ["address", "address", "address", "uint16"]]}],
        "bytecode": {"object": "0x6000"},
        "deployedBytecode": {"object": "0x60" + "00" * 32 + "00",
                             "immutableReferences": {"0": [{"start": 1, "length": 32}]}}}


def config():
    return dict(chain_id=31337, funder=F, operator=OPERATOR, merchant=M, merchant_fee_bps=100,
                executor=E, max_principal_raw=500_000_000,
                tokens=[dict(address=T, cap_raw=100_000_000, approval_raw=10_000_000)],
                routers=[dict(address=R, kind=0)])


def test_constructor_and_bounded_admin_plans():
    plan = prepare(config(), artifact())
    tx = plan["deployment_transaction"]
    assert "to" not in tx and not plan["signed"] and not plan["broadcast"]
    assert decode(["address", "address", "address", "uint16"],
                  bytes.fromhex(tx["data"][6:])) == (F, OPERATOR, M, 100)
    assert plan["constructor_paused"] and len(plan["admin_transactions"]) == 3
    approvals = [decode(["address", "uint256"], bytes.fromhex(x["data"][10:]))
                 for x in plan["approval_transactions"]]
    assert approvals == [(E, 0), (E, 10_000_000)]


@pytest.mark.parametrize("field,value", [("funder", "0x" + "0" * 40),
    ("operator", F), ("merchant_fee_bps", 1001), ("merchant_fee_bps", True),
    ("chain_id", 0)])
def test_reject_roles_and_bounds(field, value):
    cfg = config()
    cfg[field] = value
    with pytest.raises(ValueError):
        prepare(cfg, artifact())


def test_reject_unbounded_allowance_and_cap():
    cfg = config()
    cfg["tokens"][0]["approval_raw"] = 2**256 - 1
    with pytest.raises(ValueError):
        prepare(cfg, artifact())
    cfg["tokens"][0]["approval_raw"] = 0
    cfg["tokens"][0]["cap_raw"] = 500_000_001
    with pytest.raises(ValueError):
        prepare(cfg, artifact())


def test_artifact_pin_and_runtime_mask(tmp_path):
    path = tmp_path / "artifact.json"
    path.write_text(json.dumps(artifact()))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    loaded, _ = load_artifact(path, sha)
    with pytest.raises(ValueError):
        load_artifact(path, "0" * 64)
    code = "0x60" + "11" * 32 + "00"
    deployment = Deployment(chain_id=31337, executor=E, codehash=Web3.keccak(hexstr=code).hex(),
                            funder=F, operator=OPERATOR, merchant=M, merchant_fee_bps=100)
    assert verify_runtime(code, loaded, deployment)
    assert not verify_runtime(code[:-2] + "01", loaded, deployment)
    loaded["deployedBytecode"]["immutableReferences"]["0"][0]["length"] = 33
    path.write_text(json.dumps(loaded))
    with pytest.raises(ValueError):
        load_artifact(path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_cost_shortfalls_exclude_extra_chain_fees():
    costs = cost_and_funding(100, 2, 150, 20, 1000, 800)
    assert costs["native_shortfall_wei"] == "70"
    assert costs["token_shortfall_raw"] == "200"
    assert not costs["additional_chain_fees_included"]


@pytest.mark.asyncio
async def test_estimate_only_creation_and_enforces_bound():
    class RPC:
        chain_id = 31337
        async def check_chain(self, force):
            assert force
        async def call(self, method, params):
            assert method == "eth_estimateGas" and "to" not in params[0]
            assert params[0]["gas"] == hex(100_000)
            return hex(90_000)
    rpc = RPC()
    assert await estimate_creation(prepare(config(), artifact()), rpc, 100_000) == 90_000
    assert rpc.session_call_limit == 2
    with pytest.raises(ValueError):
        await estimate_creation(prepare(config(), artifact()), rpc, 20_000)
