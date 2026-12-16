import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import time
from types import SimpleNamespace

import pytest
from web3 import Web3

spec = importlib.util.spec_from_file_location("own_replay", Path("scripts/own-capital-replay.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_candidate_picks_positive_surplus_not_largest_principal():
    samples = [
        {"status": "QUOTES_MATCH", "quoted_surplus_token": n}
        for n in ("0.001079", "0.000751", "-0.008661")
    ]
    r = {"samples": samples}
    _, s = module.positive_candidate({"block_hash_unchanged": True, "routes": [r]})
    assert s is samples[0]
    with pytest.raises(ValueError):
        module.positive_candidate({"block_hash_unchanged": False})
    with pytest.raises(ValueError):
        module.positive_candidate({"block_hash_unchanged": True, "routes": []})


@pytest.fixture
def local_chain():
    root = Path.cwd()
    if not (root / "node_modules/@foundry-rs/anvil/bin.mjs").exists():
        pytest.skip("local replay integration needs npm ci")
    if not (root / "contracts/out/OwnCapitalExecutor.sol/OwnCapitalExecutor.json").exists():
        pytest.skip("local replay integration needs npm run contracts:test")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    proc = subprocess.Popen(
        [
            "node",
            "node_modules/@foundry-rs/anvil/bin.mjs",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--chain-id",
            "31337",
            "--silent",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        w3 = Web3(Web3.HTTPProvider(f"http://127.0.0.1:{port}", request_kwargs={"timeout": 2}))
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail("local anvil exited")
            try:
                if w3.eth.chain_id == 31337:
                    break
            except Exception:
                pass
            time.sleep(0.05)
        else:
            pytest.fail("local anvil did not start")

        def artifact(name):
            source = "Executor.t.sol" if name in ("Token", "RouterMock") else name + ".sol"
            return json.loads((root / f"contracts/out/{source}/{name}.json").read_text())

        def deploy(name, args=()):
            data = artifact(name)
            factory = w3.eth.contract(abi=data["abi"], bytecode=data["bytecode"]["object"])
            receipt = w3.eth.wait_for_transaction_receipt(
                factory.constructor(*args).transact({"from": w3.eth.accounts[0]})
            )
            assert receipt.status == 1
            return w3.eth.contract(address=receipt.contractAddress, abi=data["abi"])

        yield port, w3, deploy, artifact
    finally:
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.parametrize("bonus", [100, 0])
def test_replay_mutates_only_local_chain_and_measures_actual_executor_gas(local_chain, bonus):
    port, w3, deploy, artifact = local_chain
    owner = w3.eth.accounts[0]
    reserve = w3.eth.accounts[2]
    a, b = deploy("Token"), deploy("Token")
    r1, r2 = deploy("RouterMock", (0,)), deploy("RouterMock", (bonus,))
    for token, to, amount in [
        (a, reserve, 1000),
        (b, r1.address, 1_000_000),
        (a, r2.address, 1_000_000),
    ]:
        w3.eth.wait_for_transaction_receipt(
            token.functions.mint(to, amount).transact({"from": owner})
        )
    chain = SimpleNamespace(
        tokens=[
            SimpleNamespace(address=a.address, loan=True, symbol="USDC", decimals=18),
            SimpleNamespace(address=b.address, loan=False, symbol="MID", decimals=18),
        ],
        venues=[
            SimpleNamespace(router=r1.address, kind=0),
            SimpleNamespace(router=r2.address, kind=0),
        ],
        merchant_fee_bps=500,
    )
    route = {
        "route": {
            "hops": [
                {
                    "kind": 0,
                    "router": r1.address,
                    "token_in": a.address,
                    "token_out": b.address,
                    "fee": 0,
                },
                {
                    "kind": 0,
                    "router": r2.address,
                    "token_in": b.address,
                    "token_out": a.address,
                    "fee": 0,
                },
            ]
        }
    }
    sample = {"amount_in_raw": "1000", "asset": "USDC", "batched_output_raw": "1100"}
    if not bonus:
        with pytest.raises(Exception):
            module.local_replay(port, chain, route, sample, reserve, artifact("OwnCapitalExecutor"))
        assert a.functions.balanceOf(owner).call() == 1000
    else:
        result = module.local_replay(
            port, chain, route, sample, reserve, artifact("OwnCapitalExecutor")
        )
        assert result["status"] == "LOCAL_REPLAY_SUCCEEDED"
        assert result["saved_quote_matches"] and result["customer_surplus_raw"] == "95"
        assert 21000 < result["local_receipt_gas_used"] <= result["gas_estimate"]
        assert result["local_deployment_gas_used"] > 0
        assert result["production_thresholds_applied"] is False and result["live_eligible"] is False
        assert a.functions.balanceOf(owner).call() == 1095


def test_current_fee_scenario_cannot_approve_a_historical_quote():
    from flasharb.models import Policy, PricePoint
    from test_market import route

    r = {"route": route().model_dump()}
    sample = {"amount_in_raw": "1000000", "batched_output_raw": "1001079"}
    replay = {"gas_estimate": 200000, "market_block": 123}
    scenario = module.fee_scenario(
        SimpleNamespace(merchant_fee_bps=500),
        r,
        sample,
        replay,
        PricePoint(native_usd=6, loan_usd=1, updated_at=100, loan_decimals=6),
        Policy(),
        10**9,
        10**8,
        101,
    )
    assert scenario["decision"]["flash_loan_fee_usd"] == "0"
    assert scenario["decision"]["eligible"] is False
    assert scenario["not_executable_due_to_snapshot_mix"] is True
    assert scenario["fee_estimate"]["gas_limit"] == 250000
