"""Bounded fork-only administrative deployment check; never signs or broadcasts.

Example: .venv/bin/python scripts/own-capital-fork-check.py --rpc-limit 200
Optional --block N selects an explicitly historical Avalanche block. Reports contain
only sanitized case names and reasons, never upstream URLs or provider messages.
"""
import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import time

from dotenv import load_dotenv
from eth_abi import decode, encode
from fastapi import FastAPI, Request
import uvicorn
from web3 import Web3

from flasharb.config import load_config
from flasharb.market.rpc import from_config, validate_head

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("deployment_read_gate", ROOT / "scripts/bounded-fork.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


async def main(limit, out, historical_block=None):
    load_dotenv(ROOT / ".env")
    config = load_config(ROOT / "config/app.yaml")
    chain = next(c for c in config.chains if c.chain_id == 43114)
    rpc = from_config(chain, config)
    rpc.max_attempts = 1
    budget = gate.ReadBudget(rpc, limit)
    proxy = FastAPI()

    @proxy.post("/")
    async def forward(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "batch_blocked"}}
        try:
            result = await budget.call(body.get("method"), body.get("params", []))
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
        except Exception:
            return {"jsonrpc": "2.0", "id": body.get("id"),
                    "error": {"code": -32000, "message": "bounded_read_failed"}}

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(proxy, log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    report = {"chain_id": 43114, "status": "BLOCKED", "signed": False, "broadcast": False,
              "synthetic_funding": True, "market_prices_modified": False,
              "trade_executed": False, "live_ready": False,
              "trade_blocker": "administrative_check_only_no_positive_route_supplied",
              "security_review_required": True, "historical": historical_block is not None,
              "cases": []}
    try:
        while not server.started:
            if task.done():
                raise ValueError("proxy_start_failed")
            await asyncio.sleep(0.01)
        if int(await budget.call("eth_chainId", []), 16) != 43114:
            raise ValueError("wrong_chain")
        head = await budget.call("eth_getBlockByNumber", ["latest", False])
        validate_head(head, chain.max_head_age)
        block = historical_block if historical_block is not None else int(head["number"], 16)
        if not 0 < block <= int(head["number"], 16):
            raise ValueError("invalid_fork_block")
        selected = await budget.call("eth_getBlockByNumber", [hex(block), False])
        if not selected or int(selected["number"], 16) != block:
            raise ValueError("fork_block_unavailable")
        report.update(block=block, block_hash=selected["hash"], checked_at=int(time.time()))
        loan = next(t for t in chain.tokens if t.loan and t.symbol == "USDC" and t.decimals == 6)
        data = Web3.keccak(text="getReserveData(address)")[:4] + encode(["address"], [loan.address])
        raw = await budget.call("eth_call", [{"to": chain.pool, "data": "0x" + data.hex()}, hex(block)])
        reserve = decode(["(uint256,uint128,uint128,uint128,uint128,uint128,uint40,uint16,address,address,address,address,uint128,uint128,uint128)"], bytes.fromhex(raw[2:]))[0]
        atoken = reserve[8]
        if int(atoken, 16) == 0:
            raise ValueError("reserve_atoken_missing")
        venue = next(v for v in chain.venues if v.kind in (0, 1, 2))
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR"}}
        env.update(FOUNDRY_PROFILE="default", OWN_DEPLOYMENT_FORK="true",
                   FORK_RPC=f"http://127.0.0.1:{sock.getsockname()[1]}", FORK_BLOCK=str(block),
                   FORK_LOAN=loan.address, FORK_ATOKEN=atoken, FORK_ROUTER=venue.router,
                   FORK_ROUTER_KIND=str(venue.kind))
        # Reserve the final two upstream items for canonicality and chain checks.
        budget.limit = limit - 2
        proc = await asyncio.create_subprocess_exec(
            "node", "node_modules/@foundry-rs/forge/bin.mjs", "test", "--root", "contracts",
            "--match-contract", "OwnCapitalDeploymentForkTest", "--threads", "1",
            "--out", "out-fork", "--cache-path", "cache-fork",
            "--evm-version", "prague", env=env, cwd=ROOT,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 180)
        except (TimeoutError, asyncio.CancelledError):
            proc.kill()
            await proc.communicate()
            raise ValueError("fork_timeout_or_cancelled") from None
        log = stdout.decode(errors="replace")
        report["cases"] = re.findall(r"\[(?:PASS|FAIL[^\]]*)\] [A-Za-z_][A-Za-z_0-9]*\(\)", log)
        passed = proc.returncode == 0 and bool(re.search(r"1 passed; 0 failed", log))
        if budget.blocked:
            raise ValueError(budget.blocked)
        budget.limit = limit
        after = await budget.call("eth_getBlockByNumber", [hex(block), False])
        report["canonical_unchanged"] = bool(after and after["hash"] == selected["hash"])
        chain_ok = int(await budget.call("eth_chainId", []), 16) == 43114
        if not chain_ok or not report["canonical_unchanged"]:
            raise ValueError("chain_or_canonical_block_changed")
        if not passed:
            raise ValueError("administrative_fork_suite_failed")
        report["status"] = "ADMINISTRATIVE_FORK_PASS"
    except Exception as error:
        # Only explicit local reason strings; no provider URLs, headers or source logs.
        report["reason"] = str(error) if type(error) is ValueError and re.fullmatch(
            r"[a-z_]+", str(error)) else "bounded_fork_check_failed"
    finally:
        server.should_exit = True
        await task
        await rpc.close()
        report.update(requests=budget.used, request_limit=limit)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report), flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc-limit", type=int, choices=range(20, 201), default=200)
    parser.add_argument("--block", type=int)
    parser.add_argument("--out", type=Path, default=ROOT / "data/own-capital-deployment-fork.json")
    args = parser.parse_args()
    asyncio.run(main(args.rpc_limit, args.out, args.block))
