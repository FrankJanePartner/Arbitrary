"""Replay one saved positive quote on ephemeral local Anvil; no mainnet writes."""

import argparse
import asyncio
import importlib.util
import json
import os
import socket
import time
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from eth_abi import decode, encode
from fastapi import FastAPI, Request
from web3 import Web3
import uvicorn

from flasharb.config import load_config, validate_route
from flasharb.models import Route, Quote, FeeEstimate
from flasharb.market.rpc import from_config
from flasharb.market.prices import prices
from flasharb.own_capital.economics import evaluate_own_capital

LAB = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("read_gate", LAB / "scripts/bounded-fork.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def positive_candidate(report):
    if not report.get("block_hash_unchanged"):
        raise ValueError("unstable saved block")
    options = [
        (r, s)
        for r in report["routes"]
        for s in r["samples"]
        if s.get("status") == "QUOTES_MATCH" and Decimal(s["quoted_surplus_token"]) > 0
    ]
    if not options:
        raise ValueError("no positive quoted surplus")
    return max(options, key=lambda row: Decimal(row[1]["quoted_surplus_token"]))


def local_replay(port, chain, route, sample, reserve, artifact):
    # Every mutation below is sent ONLY to this newly launched local chain.
    w3 = Web3(Web3.HTTPProvider(f"http://127.0.0.1:{port}", request_kwargs={"timeout": 25}))
    if w3.eth.chain_id != 31337:
        raise ValueError("local chain ID guard failed")
    owner = w3.eth.accounts[0]
    merchant = w3.eth.accounts[1]

    def control(method, args):
        response = w3.provider.make_request(method, args)
        if "error" in response:
            raise ValueError("local control failed")

    def send(tx):
        receipt = w3.eth.wait_for_transaction_receipt(tx, timeout=30)
        if receipt.status != 1:
            raise ValueError("local transaction reverted")
        return receipt

    def contract(address, abi):
        return w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)

    erc = [
        {
            "type": "function",
            "name": "transfer",
            "stateMutability": "nonpayable",
            "inputs": [{"name": "to", "type": "address"}, {"name": "amount", "type": "uint256"}],
            "outputs": [{"name": "", "type": "bool"}],
        },
        {
            "type": "function",
            "name": "approve",
            "stateMutability": "nonpayable",
            "inputs": [{"name": "to", "type": "address"}, {"name": "amount", "type": "uint256"}],
            "outputs": [{"name": "", "type": "bool"}],
        },
        {
            "type": "function",
            "name": "balanceOf",
            "stateMutability": "view",
            "inputs": [{"name": "who", "type": "address"}],
            "outputs": [{"name": "", "type": "uint256"}],
        },
    ]
    amount = int(sample["amount_in_raw"])
    loan = next(t for t in chain.tokens if t.loan and t.symbol == sample["asset"])
    token = contract(loan.address, erc)
    # Impersonation and funding affect ONLY the ephemeral fork, never a real wallet.
    control("anvil_impersonateAccount", [reserve])
    control("anvil_setBalance", [reserve, hex(10**20)])
    send(token.functions.transfer(owner, amount).transact({"from": reserve}))
    control("anvil_stopImpersonatingAccount", [reserve])
    factory = w3.eth.contract(abi=artifact["abi"], bytecode=artifact["bytecode"]["object"])
    deployed = send(
        factory.constructor(owner, owner, merchant, chain.merchant_fee_bps).transact(
            {"from": owner}
        )
    )
    executor = contract(deployed.contractAddress, artifact["abi"])
    for item in chain.tokens:
        cap = amount if item.address.lower() == loan.address.lower() else 0
        send(executor.functions.setToken(item.address, True, cap).transact({"from": owner}))
    for router, kind in dict((h["router"], h["kind"]) for h in route["route"]["hops"]).items():
        venue = next(
            v for v in chain.venues if v.router.lower() == router.lower() and v.kind == kind
        )
        send(executor.functions.setRouter(venue.router, kind, True).transact({"from": owner}))
    send(token.functions.approve(deployed.contractAddress, amount).transact({"from": owner}))
    send(executor.functions.setPaused(False).transact({"from": owner}))
    now = w3.eth.get_block("latest").timestamp
    hops = [
        (
            h["kind"],
            Web3.to_checksum_address(h["router"]),
            Web3.to_checksum_address(h["token_in"]),
            Web3.to_checksum_address(h["token_out"]),
            h["fee"],
            1,
        )
        for h in route["route"]["hops"]
    ]
    # One raw-unit minimum is for diagnostic gas measurement only. This is NOT
    # the configured production USD/slippage/safety threshold and must not be used live.
    call = executor.functions.executeOwn(
        bytes.fromhex("11" * 32), loan.address, amount, hops, 1, now + 120
    )
    before = token.functions.balanceOf(owner).call()
    estimated = call.estimate_gas({"from": owner})
    receipt = send(call.transact({"from": owner, "gas": estimated * 125 // 100 + 1}))
    end = token.functions.balanceOf(owner).call()
    quoted_surplus = int(sample["batched_output_raw"]) - amount
    expected_customer = quoted_surplus - quoted_surplus * chain.merchant_fee_bps // 10000
    matches = end - before == expected_customer
    return {
        "status": "LOCAL_REPLAY_SUCCEEDED" if matches else "LOCAL_QUOTE_MISMATCH",
        "saved_quote_customer_surplus_raw": str(expected_customer),
        "saved_quote_matches": matches,
        "local_chain_id": 31337,
        "input_raw": str(amount),
        "customer_surplus_raw": str(end - before),
        "customer_surplus_token": str(Decimal(end - before) / 10**loan.decimals),
        "gas_estimate": estimated,
        "local_receipt_gas_used": receipt.gasUsed,
        "local_deployment_gas_used": deployed.gasUsed,
        "merchant_fee_bps": chain.merchant_fee_bps,
        "diagnostic_minimum_raw": 1,
        "production_thresholds_applied": False,
        "live_eligible": False,
    }


def fee_scenario(chain, route, sample, replay, price, policy, gas_price, tip, now):
    gas = (replay["gas_estimate"] * 125 + 99) // 100
    maximum = max(1, 2 * gas_price + tip)
    fees = FeeEstimate(
        gas_limit=gas,
        max_fee_per_gas=maximum,
        priority_fee=min(tip, maximum),
        max_native_cost=gas * maximum,
        expected_native_cost=gas * gas_price,
        components={"execution_max": gas * maximum},
    )
    quote = Quote(
        route=Route(**route["route"]),
        block_number=replay["market_block"],
        amount_in=int(sample["amount_in_raw"]),
        amount_out=int(sample["batched_output_raw"]),
        hop_outputs=[],
    )
    decision = evaluate_own_capital(quote, fees, price, policy, now, chain.merchant_fee_bps)
    return {
        "decision": decision.model_dump(mode="json"),
        "fee_estimate": fees.model_dump(mode="json"),
        "not_executable_due_to_snapshot_mix": True,
        "note": "Historical replay gas and quote, current fee/price scenario; not a live candidate",
    }


async def main(args):
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    config = load_config(args.config)
    saved = json.loads(args.report.read_text())
    route, sample = positive_candidate(saved)
    chain = next(c for c in config.chains if c.chain_id == saved["chain_id"])
    if chain.chain_id != 43114 or chain.fee_model != "evm":
        raise ValueError("this first replay is limited to configured Avalanche EVM")
    checked_route = Route(**route["route"])
    if checked_route.chain_id != chain.chain_id:
        raise ValueError("route chain mismatch")
    validate_route(checked_route, chain.tokens, [v.router for v in chain.venues])
    loan = next(t for t in chain.tokens if t.loan and t.symbol == sample["asset"])
    if not 0 < int(sample["amount_in_raw"]) <= 1000 * 10**loan.decimals:
        raise ValueError("diagnostic amount outside bounds")
    artifact = json.loads(
        (LAB / "contracts/out/OwnCapitalExecutor.sol/OwnCapitalExecutor.json").read_text()
    )
    rpc = from_config(chain, config)
    rpc.max_attempts = 1
    rpc.session_call_limit = args.rpc_limit
    budget = gate.ReadBudget(rpc, args.rpc_limit)
    app = FastAPI()

    @app.post("/")
    async def proxy(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "batch_blocked"},
            }
        try:
            result = await budget.call(body.get("method"), body.get("params", []))
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
        except ValueError as error:
            return {
                "jsonrpc": "2.0",
                "id": body.get("id"),
                "error": {"code": -32000, "message": str(error)},
            }

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    process = None
    result = {
        "chain_id": chain.chain_id,
        "broadcast": False,
        "status": "BLOCKED",
        "market_block": saved["block"],
        "synthetic_funding": True,
        "synthetic_pool_prices": False,
        "warning": "Historical local replay only; no earned profit or current live eligibility",
    }
    try:
        while not server.started:
            if task.done():
                raise ValueError("proxy startup failed")
            await asyncio.sleep(0.01)
        if int(await budget.call("eth_chainId", []), 16) != chain.chain_id:
            raise ValueError("wrong upstream chain")
        block = await budget.call("eth_getBlockByNumber", [hex(saved["block"]), False])
        if not block or block["hash"] != saved["block_hash"]:
            raise ValueError("saved block changed")
        loan = next(t for t in chain.tokens if t.loan and t.symbol == sample["asset"])
        calldata = Web3.keccak(text="getReserveData(address)")[:4] + encode(
            ["address"], [loan.address]
        )
        raw = await budget.call(
            "eth_call", [{"to": chain.pool, "data": "0x" + calldata.hex()}, hex(saved["block"])]
        )
        data = decode(
            [
                "(uint256,uint128,uint128,uint128,uint128,uint128,uint40,uint16,address,address,address,address,uint128,uint128,uint128)"
            ],
            bytes.fromhex(raw[2:]),
        )[0]
        reserve = Web3.to_checksum_address(data[8])
        port_socket = socket.socket()
        port_socket.bind(("127.0.0.1", 0))
        port = port_socket.getsockname()[1]
        port_socket.close()
        env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
        process = await asyncio.create_subprocess_exec(
            "node",
            "node_modules/@foundry-rs/anvil/bin.mjs",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--chain-id",
            "31337",
            "--fork-url",
            f"http://127.0.0.1:{sock.getsockname()[1]}",
            "--fork-block-number",
            str(saved["block"]),
            "--silent",
            cwd=LAB,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def run():
            import httpx

            for _ in range(100):
                if process.returncode is not None:
                    raise ValueError("local fork exited")
                try:
                    async with httpx.AsyncClient(timeout=1) as client:
                        response = await client.post(
                            f"http://127.0.0.1:{port}",
                            json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []},
                        )
                    if response.json().get("result") == hex(31337):
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise ValueError("local fork startup timeout")
            return await asyncio.to_thread(
                local_replay, port, chain, route, sample, reserve, artifact
            )

        replay = await asyncio.wait_for(run(), timeout=120)
        result.update(
            replay,
            route_id=route["route_id"],
            quoted_output_token=sample["batched_output_token"],
            configured_min_profit_usd=str(config.policy.min_profit_usd),
            configured_safety_buffer_usd=str(config.policy.safety_buffer_usd),
        )
        after = await budget.call("eth_getBlockByNumber", [hex(saved["block"]), False])
        result["block_hash_unchanged"] = bool(after and after["hash"] == saved["block_hash"])
        if not result["block_hash_unchanged"]:
            result["status"] = "BLOCK_CHANGED"
        elif replay.get("saved_quote_matches"):
            try:
                current = await rpc.head(chain.max_head_age)
                current_block = int(current["number"], 16)
                now = int(time.time())
                price = await prices(
                    chain, rpc, loan, current_block, now, config.policy.price_max_age
                )
                gas_price = int(await rpc.call("eth_gasPrice", []), 16)
                tip = int(await rpc.call("eth_maxPriorityFeePerGas", []), 16)
                result["fee_scenario"] = fee_scenario(
                    chain,
                    route,
                    sample,
                    replay | {"market_block": saved["block"]},
                    price,
                    config.policy,
                    gas_price,
                    tip,
                    int(time.time()),
                )
                result["fee_scenario"].update(
                    fee_price_block=current_block,
                    fee_sampled_at=int(time.time()),
                    market_block=saved["block"],
                )
            except Exception as error:
                result["fee_scenario"] = {"status": "BLOCKED", "reason": type(error).__name__}
    except Exception as error:
        result["reason"] = budget.blocked or type(error).__name__
        result["status"] = "REPLAY_UNVERIFIED" if "local_receipt_gas_used" in result else "BLOCKED"
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
        server.should_exit = True
        await task
        result["rpc_usage"] = rpc.usage_snapshot()
        result["upstream_request_limit"] = args.rpc_limit
        await rpc.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/app.yaml"))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("data/own-capital-replay.json"))
    parser.add_argument("--rpc-limit", type=int, default=240, choices=range(20, 501))
    asyncio.run(main(parser.parse_args()))
