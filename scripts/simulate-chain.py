"""Bounded single-chain scan with temporary worker state and no signer or broadcast."""
import argparse
import asyncio
import json
import tempfile
from decimal import Decimal
from pathlib import Path

from flasharb.config import load_config
from flasharb.market.rpc import from_config, RpcError
from flasharb.storage.db import Store
from flasharb.worker import Worker, rejection_reason


def route_results(store, chain_id):
    rows = store.rows("SELECT payload FROM observations WHERE chain_id=? ORDER BY id", (chain_id,))
    outcomes = [json.loads(row["payload"]) for row in rows]
    decisions = [{
        "route_id": row.get("route_id"), "route": row.get("route_label"),
        "status": row["status"], "stage": row.get("stage"), "reasons": row.get("reasons", []),
        "economics": row.get("decision") or {
            "status": "not_evaluated", "expected_net_usd": None,
            "reason": (row.get("reasons") or ["not_reached"])[0],
        },
        "executor_simulation": row.get("executor_simulation"),
    } for row in outcomes]
    return {"route_outcomes": outcomes, "decisions": decisions,
            "executor_simulation_routes": sum(
                row.get("executor_simulation", {}).get("initial", "not_attempted") != "not_attempted"
                for row in outcomes),
            "positive_net_routes": sum(
                Decimal(row["decision"]["expected_net_usd"]) > 0
                for row in outcomes if row.get("decision"))}


async def main(chain_id, limit, out, routes=2, route_offset=0):
    if not 1 <= routes <= 100 or not 3 <= limit <= 1000 or route_offset < 0:
        raise ValueError("invalid bounded search settings")
    config = load_config(Path("config/app.yaml"))
    chain = next(c for c in config.chains if c.chain_id == chain_id)
    # Count requests in the real quota store, but never alter the operating mode,
    # policy, pause, observations or pending transactions of the real worker.
    rpc = from_config(chain, config)
    rpc.max_attempts = 1
    rpc.session_call_limit = limit
    result = {"chain_id": chain_id, "broadcast": False, "status": "BLOCKED"}
    with tempfile.TemporaryDirectory(prefix="arbitrary-simulation-") as directory:
        store = Store(Path(directory) / "simulation.db")
        try:
            worker = Worker(config, store, mode="simulate")
            config.policy.max_route_quotes = routes
            config.policy.size_samples = 2
            worker._route_cursor[chain_id] = route_offset
            await worker.reconcile(chain, rpc)
            await worker.scan(chain, rpc, "simulate")
            result.update(status="SCAN_COMPLETED", last_scan=store.get_state(f"last_scan:{chain_id}"),
                          last_quote=store.get_state(f"last_quote:{chain_id}"),
                          last_rejection=store.get_state(f"last_rejection:{chain_id}"))
            result["warning"] = "Scan completion does not imply a passing executor simulation or profit"
        except Exception as error:
            result["reason"] = str(error) if isinstance(error, RpcError) else rejection_reason(error)
        finally:
            result.update(route_results(store, chain_id))
            result.update(last_scan=store.get_state(f"last_scan:{chain_id}"),
                          last_quote=store.get_state(f"last_quote:{chain_id}"),
                          last_rejection=store.get_state(f"last_rejection:{chain_id}"),
                          requested_routes=routes, route_offset=route_offset)
            result["rpc_usage"] = rpc.usage_snapshot()
            store.close()
            await rpc.close()
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", type=int, choices=(1, 10, 137, 42161, 43114, 8453), required=True)
    parser.add_argument("--rpc-limit", type=int, default=120, choices=range(3, 1001), metavar="3..1000")
    parser.add_argument("--routes", type=int, default=2, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--route-offset", type=int, default=0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.chain, args.rpc_limit, args.out, args.routes, args.route_offset))
