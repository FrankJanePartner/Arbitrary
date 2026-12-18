"""Read-only/status, emergency stop and offline one-trade approval proposals.

No enable, unlock, sign, deploy, approve, transfer or submit command is exposed.
"""
import argparse
import asyncio
import json
import secrets
import time
from pathlib import Path

from flasharb.config import load_config
from flasharb.market.rpc import from_config
from flasharb.own_capital.accounting import reconcile_own
from flasharb.own_capital.journal import OwnJournal
from flasharb.own_capital.risk import CapitalRisk, OneTradeApproval, digest, verify_approval
from flasharb.own_capital.validation import Deployment
from flasharb.storage.db import Store


async def main(args):
    config=load_config(args.config)
    if args.command in ("proposal","verify-approval"):
        risk=CapitalRisk.model_validate_json(args.risk.read_text())
        deployment=Deployment.model_validate_json(args.deployment.read_text())
        candidate=json.loads(args.candidate.read_text())
        if args.command=="proposal":
            approval=OneTradeApproval(approval_id=secrets.token_hex(32),risk_digest=digest(risk),
                deployment_digest=digest(deployment),candidate_digest=digest(candidate),nonce=args.nonce,
                expires_at=int(time.time())+args.valid_seconds,max_gas=args.max_gas,
                max_fee_per_gas=args.max_fee,max_priority_fee=args.max_priority,allow_cancel=True)
            print(json.dumps({"approval":approval.model_dump(mode="json"),
                "message":approval.message().body.decode(),"signed":False,"funding_allowed":False,
                "warning":"Offline proposal only. No signature, authorization, enable or reservation recorded."},indent=2))
        else:
            payload=json.loads(args.approval.read_text())
            approval=OneTradeApproval.model_validate(payload["approval"])
            verified=verify_approval(approval,payload["signatures"],risk,deployment,candidate)
            print(json.dumps({"signatures_valid":True,"approval_digest":verified,"funding_allowed":False,
                "warning":"Verification does not resume, enable or submit."}))
        return
    store=Store(args.db or Path(config.data_dir)/"arbitrary.db")
    journal=OwnJournal(store,config.timezone)
    try:
        if args.command=="stop":
            journal.stop("operator_local_emergency_stop")
        if args.command=="reconcile":
            chain=next(c for c in config.chains if c.chain_id==args.chain)
            rpc=from_config(chain,config,store=store)
            rpc.max_attempts=1
            rpc.session_call_limit=args.rpc_limit
            try:
                outcomes=await reconcile_own(journal,chain,rpc,max_intents=args.max_intents)
                print(json.dumps({"outcomes":outcomes,"rpc_usage":rpc.usage_snapshot()},indent=2))
            finally:
                await rpc.close()
        active=[{k:r[k] for k in ("id","chain_id","operator","asset","nonce","principal","gas_native","gas_usd","status")}
                for r in journal.active()]
        print(json.dumps({"halted":journal.halted(),"active":active,"performance":journal.performance(),
            "funding_allowed":False,"live_ready":False,"signing_cli_available":False},indent=2))
    finally:
        store.close()


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,default=Path("config/app.yaml"))
    p.add_argument("--db",type=Path)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("status")
    sub.add_parser("stop")
    s=sub.add_parser("reconcile")
    s.add_argument("--chain",type=int,choices=(1,10,137,8453,42161,43114),required=True)
    s.add_argument("--rpc-limit",type=int,choices=range(10,201),default=80)
    s.add_argument("--max-intents",type=int,choices=range(1,11),default=2)
    for name in ("proposal","verify-approval"):
        s=sub.add_parser(name)
        for field in ("risk","deployment","candidate"):
            s.add_argument("--"+field,type=Path,required=True)
        if name=="proposal":
            s.add_argument("--nonce",type=int,required=True)
            s.add_argument("--max-gas",type=int,required=True)
            s.add_argument("--max-fee",type=int,required=True,help="wei per gas")
            s.add_argument("--max-priority",type=int,required=True,help="wei per gas")
            s.add_argument("--valid-seconds",type=int,choices=range(30,3601),default=600)
        else:
            s.add_argument("--approval",type=Path,required=True)
    return p


if __name__=="__main__":
    asyncio.run(main(parser().parse_args()))
