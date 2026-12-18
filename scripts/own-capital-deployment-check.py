"""Prepare unsigned deployment JSON; offline unless --estimate is explicit."""
import argparse
import asyncio
import json
from pathlib import Path

from flasharb.config import load_config
from flasharb.market.rpc import from_config
from flasharb.own_capital.deployment import load_artifact, prepare, estimate_creation


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--artifact-sha256", required=True)
    parser.add_argument("--estimate", action="store_true")
    parser.add_argument("--rpc-env")
    parser.add_argument("--gas-ceiling", type=int)
    parser.add_argument("--app-config",type=Path,default=Path("config/app.yaml"))
    args = parser.parse_args()
    artifact, digest = load_artifact(args.artifact, args.artifact_sha256)
    with open(args.config) as handle:
        plan = prepare(json.load(handle), artifact)
    plan["artifact_sha256"] = digest
    if args.estimate:
        if not args.rpc_env or args.gas_ceiling is None:
            parser.error("--estimate requires --rpc-env and --gas-ceiling")
        app=load_config(args.app_config)
        chain=next(c for c in app.chains if c.chain_id==plan["deployment_transaction"]["chainId"])
        chain=chain.model_copy(update={"rpc_env":args.rpc_env})
        rpc=from_config(chain,app)
        rpc.max_attempts=1
        try:
            plan["creation_gas_estimate"] = await estimate_creation(plan, rpc, args.gas_ceiling)
        finally:
            await rpc.close()
    elif args.rpc_env or args.gas_ceiling is not None:
        parser.error("RPC arguments require --estimate")
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
