"""Bounded unsigned own-capital research; deliberately contains no submit command."""
import argparse
import asyncio
import json
import time
import uuid
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from flasharb.config import load_config
from flasharb.market.rpc import from_config
from flasharb.own_capital.discovery import discover, safe_reason
from flasharb.own_capital.graph import DEFAULT_SIZES, research_sizes
from flasharb.own_capital.economics import validate_lab_policy
from flasharb.own_capital.registry import laboratory_chain
from flasharb.own_capital.validation import Deployment, funding_gate, validate_candidate


def write_evidence(directory, label, result):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{time.time_ns()}-{label}-{uuid.uuid4().hex[:8]}.json"
    # Never overwrite earlier operator evidence, even across simultaneous runs.
    with path.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    return str(path)


async def main(args):
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    config = load_config(args.config)
    validate_lab_policy(config.policy)
    if args.command == "funding-gate":
        validation = json.loads(args.report.read_text())
        deployment = Deployment.model_validate_json(args.deployment.read_text()) if args.deployment else None
        print(json.dumps(funding_gate(validation, deployment), indent=2))
        return
    if args.command == "validate":
        deployment = Deployment.model_validate_json(args.deployment.read_text())
        saved = json.loads(args.report.read_text())
        if not saved.get("snapshot_valid"):
            raise ValueError("saved discovery snapshot was not validated")
        row = saved["routes"][args.route]
        sample = row["samples"][args.sample]
        candidate = {"route": row["route"], "amount_in_raw": sample["amount_in_raw"]}
        chain = laboratory_chain(next(c for c in config.chains if c.chain_id == deployment.chain_id))
        if saved["chain_id"] != chain.chain_id:
            raise ValueError("report_deployment_chain_mismatch")
        rpc = from_config(chain, config)
        rpc.max_attempts = 1
        rpc.session_call_limit = args.rpc_limit
        try:
            result = await validate_candidate(chain, config.policy, rpc, candidate, deployment)
        finally:
            await rpc.close()
        result["evidence_file"] = write_evidence(args.out, "validation", result)
        print(json.dumps(result, indent=2))
        return
    research_sizes(args.amounts)
    clients, offsets, used, cycles = {}, {}, 0, args.cycles if args.command == "observe" else 1
    try:
        for cycle in range(cycles):
            for chain_id in args.chains:
                if used >= args.total_rpc_limit:
                    print(json.dumps({"status": "GLOBAL_BUDGET_STOP", "request_units": used}))
                    return
                chain = laboratory_chain(next(c for c in config.chains if c.chain_id == chain_id))
                rpc, before, result = None, None, None
                try:
                    if chain_id not in clients:
                        clients[chain_id] = from_config(chain, config)
                    rpc = clients[chain_id]
                    before = rpc.usage_snapshot()["request_units"]
                    remaining = min((args.rpc_limit - before) // (cycles - cycle),
                                    args.total_rpc_limit - used)
                    if remaining <= 0:
                        continue
                    rpc.session_call_limit = before + remaining
                    result = await discover(chain, config.policy, rpc, sizes=args.amounts,
                        pool_checks=args.pool_checks, route_limit=args.routes,
                        offset=offsets.get(chain_id, args.pool_offset),
                        batch=args.batch_reads, refine=args.refine)
                    offsets[chain_id] = result.get("next_pool_offset", args.pool_offset)
                    if args.deployment and result.get("snapshot_valid"):
                        deployment = Deployment.model_validate_json(args.deployment.read_text())
                        if deployment.chain_id == chain_id:
                            result["candidate_validations"] = []
                            candidates = sorted(
                                ((r, s) for r in result["routes"] for s in r["samples"]
                                 if s.get("promising")),
                                key=lambda pair: Decimal(pair[1]["net_usd_upper_bound_before_real_gas"]),
                                reverse=True)
                            for row, sample in candidates[:args.validate_candidates]:
                                validated = await validate_candidate(chain, config.policy, rpc,
                                    {"route": row["route"], "amount_in_raw": sample["amount_in_raw"]}, deployment)
                                result["candidate_validations"].append(validated)
                            for stage in ("simulation_positive", "economically_eligible"):
                                result["summary"][stage] = sum(v[stage] for v in result["candidate_validations"])
                            result.pop("execution_blocker", None)
                except Exception as error:
                    if result is not None:
                        result.update(status="PARTIAL_VALIDATION", validation_error=safe_reason(error))
                    else:
                        result = {"chain_id": chain_id, "status": "BLOCKED", "reason": safe_reason(error),
                                  "broadcast": False, "live_ready": False}
                finally:
                    if rpc is not None and before is not None:
                        used += rpc.usage_snapshot()["request_units"] - before
                        if result is not None:
                            result["rpc_usage"] = rpc.usage_snapshot()
                path = write_evidence(args.out, f"{chain_id}-cycle-{cycle}", result)
                print(json.dumps({k: result[k] for k in ("chain_id", "status", "reason", "summary",
                    "pools_found", "routes_found", "rpc_usage", "oracle_blocker",
                    "validation_error") if k in result}
                    | {"evidence": path, "global_request_units": used}), flush=True)
            if cycle + 1 < cycles and used < args.total_rpc_limit:
                await asyncio.sleep(args.interval)
    finally:
        for rpc in clients.values():
            await rpc.close()


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=Path("config/app.yaml"))
    p.add_argument("--out", type=Path, default=Path("data/own-capital-lab"))
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("discover", "observe"):
        s = sub.add_parser(name)
        s.add_argument("--chains", nargs="+", type=int, choices=(1,10,137,43114,8453,42161), default=[8453,42161])
        s.add_argument("--amounts", nargs="+", default=list(DEFAULT_SIZES))
        s.add_argument("--rpc-limit", type=int, choices=range(20,1001), default=300,
                       help="total request items per chain across all cycles")
        s.add_argument("--total-rpc-limit", type=int, choices=range(20,3001), default=600)
        s.add_argument("--pool-checks", type=int, choices=range(1,257), default=24)
        s.add_argument("--pool-offset", type=int, choices=range(0,10001), default=0)
        s.add_argument("--routes", type=int, choices=range(1,257), default=8)
        s.add_argument("--refine", type=int, choices=range(0,9), default=2)
        s.add_argument("--batch-reads", action="store_true",
                       help="opt in only if provider supports JSON-RPC batches; items still consume quota")
        s.add_argument("--deployment", type=Path,
                       help="optional verified own-capital deployment manifest for unsigned candidate simulations")
        s.add_argument("--validate-candidates", type=int, choices=range(1,4), default=1)
        if name == "observe":
            s.add_argument("--cycles", type=int, choices=range(1,25), default=2)
            s.add_argument("--interval", type=int, choices=range(240,3601), default=240)
    s = sub.add_parser("validate")
    s.add_argument("--report", type=Path, required=True)
    s.add_argument("--deployment", type=Path, required=True)
    s.add_argument("--route", type=int, default=0)
    s.add_argument("--sample", type=int, default=0)
    s.add_argument("--rpc-limit", type=int, choices=range(20,361), default=160)
    s = sub.add_parser("funding-gate")
    s.add_argument("--report", type=Path, required=True)
    s.add_argument("--deployment", type=Path)
    return p


if __name__ == "__main__":
    asyncio.run(main(parser().parse_args()))
