"""One configured chain through a quota-counted, read-only loopback proxy.

No upstream endpoint is passed to Forge or written into its logs. Manufactured
fork prices establish protocol compatibility only, never market profitability.
"""
import argparse
import asyncio
import json
import os
import re
import socket
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

from flasharb.config import load_config
from flasharb.market.rpc import from_config, RpcError

READ_METHODS = {
    "eth_chainId", "eth_blockNumber", "eth_getBlockByNumber", "eth_getBlockByHash",
    "eth_getBalance", "eth_getCode", "eth_getStorageAt", "eth_getTransactionCount",
    "eth_call", "eth_getTransactionByHash", "eth_getTransactionReceipt", "net_version",
}


class ReadBudget:
    def __init__(self, rpc, limit):
        self.rpc = rpc
        self.limit = limit
        self.used = 0
        self.blocked = None
        self.lock = asyncio.Lock()

    async def call(self, method, params):
        async with self.lock:
            if method not in READ_METHODS:
                raise ValueError("non_read_method_blocked")
            if self.blocked:
                raise ValueError(self.blocked)
            if self.used >= self.limit:
                self.blocked = "fork_request_budget_exhausted"
                raise ValueError(self.blocked)
            self.used += 1
            try:
                return await self.rpc.call(method, params)
            except RpcError:
                self.blocked = "upstream_rpc_blocked"
                raise ValueError(self.blocked) from None


async def main(chain_id, limit, out):
    config = load_config(Path("config/app.yaml"))
    chain = next(c for c in config.chains if c.chain_id == chain_id)
    rpc = from_config(chain, config)
    rpc.max_attempts = 1
    budget = ReadBudget(rpc, limit)
    proxy = FastAPI()

    @proxy.post("/")
    async def forward(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": {"code": -32600, "message": "batch_blocked"}})
        try:
            result = await budget.call(body.get("method"), body.get("params", []))
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
        except ValueError as error:
            return {"jsonrpc": "2.0", "id": body.get("id"),
                    "error": {"code": -32000, "message": str(error)}}

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(proxy, log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    report = {"chain_id": chain_id, "checked_at": int(time.time()), "status": "BLOCKED",
              "synthetic_market": True, "production_authorized": False, "suites": []}
    try:
        while not server.started:
            if task.done():
                await task
                raise ValueError("proxy_start_failed")
            await asyncio.sleep(0.01)
        if int(await budget.call("eth_chainId", []), 16) != chain_id:
            raise ValueError("wrong_chain")
        block = int(await budget.call("eth_blockNumber", []), 16)
        report["block"] = block
        loan = next(t for t in chain.tokens if t.loan)
        # This setup read is counted by the same budget as every Forge read.
        from eth_abi import encode, decode
        from web3 import Web3
        data = Web3.keccak(text="getReserveData(address)")[:4] + encode(["address"], [loan.address])
        raw = await budget.call("eth_call", [{"to": chain.pool, "data": "0x" + data.hex()}, hex(block)])
        reserve = decode(["(uint256,uint128,uint128,uint128,uint128,uint128,uint40,uint16,address,address,address,address,uint128,uint128,uint128)"], bytes.fromhex(raw[2:]))[0]
        v3 = next(v for v in chain.venues if v.kind == 2)
        v2 = next(v for v in chain.venues if v.kind == 0)
        env = os.environ.copy() | {
            "FOUNDRY_PROFILE": "fork", "FORK_RPC": f"http://127.0.0.1:{sock.getsockname()[1]}",
            "FORK_BLOCK": str(block), "FORK_LOAN": loan.address, "FORK_POOL": chain.pool,
            "FORK_ATOKEN": reserve[8], "FORK_FACTORY": v3.factory, "FORK_ROUTER": v3.router,
            "FORK_V2_FACTORY": v2.factory, "FORK_V2_ROUTER": v2.router,
        }
        for suite in ("ProtocolForkTest", "ProtocolV2ForkTest"):
            proc = await asyncio.create_subprocess_exec(
                "node", "node_modules/@foundry-rs/forge/bin.mjs", "test", "--root", "contracts",
                "--match-contract", suite, "--threads", "1", env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=150)
            except (TimeoutError, asyncio.CancelledError):
                proc.kill()
                await proc.communicate()
                raise ValueError("fork_timeout_or_cancelled") from None
            log = stdout.decode(errors="replace")
            passed = proc.returncode == 0 and bool(re.search(r"2 passed; 0 failed", log))
            # Retain test names/results only. Never retain untrusted provider/compiler logs.
            cases = re.findall(r"\[(?:PASS|FAIL[^\]]*)\] [A-Za-z_][A-Za-z_0-9]*\(\)", log)
            report["suites"].append({"suite": suite, "passed": passed, "cases": cases})
            print(json.dumps({"suite": suite, "passed": passed, "requests": budget.used}), flush=True)
            if not passed:
                report["reason"] = budget.blocked or "fork_suite_failed"
                break
        if len(report["suites"]) == 2 and all(s["passed"] for s in report["suites"]):
            report["status"] = "PROTOCOL_FORK_PASS"
    except ValueError as error:
        report["reason"] = str(error)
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
    parser.add_argument("--chain", type=int, choices=(1, 10, 137, 42161, 43114, 8453), required=True)
    parser.add_argument("--rpc-limit", type=int, default=200, choices=range(3, 1001), metavar="3..1000")
    parser.add_argument("--out", type=Path, default=Path("data/bounded-fork.json"))
    args = parser.parse_args()
    asyncio.run(main(args.chain, args.rpc_limit, args.out))
