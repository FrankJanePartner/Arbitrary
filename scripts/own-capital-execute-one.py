"""Disabled-by-default one-shot entry point. Never invoked by discovery or workers.

Default invocation validates only. --execute is a future separately authorized
operation requiring two signatures, reviewed release, risk, identity and journal.
No unattended password option, production worker mutation or trading loop exists.
"""
import argparse
import asyncio
import getpass
import json
import sys
from pathlib import Path

from flasharb.config import load_config
from flasharb.execution.signer import Signer
from flasharb.market.rpc import from_config
from flasharb.own_capital.accounting import reconcile_own
from flasharb.own_capital.journal import OwnJournal
from flasharb.own_capital.lifecycle import OwnExecution
from flasharb.own_capital.registry import laboratory_chain
from flasharb.own_capital.risk import CapitalRisk, OneTradeApproval, verify_approval
from flasharb.own_capital.validation import Deployment,validate_candidate
from flasharb.storage.db import Store


def release_preflight(args,risk,chain,deployment,candidate,payload):
    if (not args.release_reviewed or not risk.enabled or not all((risk.dedicated_wallet_reviewed,
        risk.token_behavior_reviewed,risk.independent_security_reviewed,risk.fee_hard_cap_reviewed))):
        raise ValueError("disabled: independent release and risk reviews required")
    if chain.fee_model=="op":
        raise ValueError("OP total fee hard cap unproven")
    if not args.keystore or not sys.stdin.isatty():
        raise ValueError("interactive dedicated keystore required")
    if args.keystore.stat().st_mode & 0o077:
        raise ValueError("dedicated keystore must have mode0600")
    approval=OneTradeApproval.model_validate(payload["approval"])
    verified=verify_approval(approval,payload["signatures"],risk,deployment,candidate)
    return approval,verified


async def main(args):
    app=load_config(args.config)
    risk=CapitalRisk.model_validate_json(args.risk.read_text())
    deployment=Deployment.model_validate_json(args.deployment.read_text())
    candidate=json.loads(args.candidate.read_text())
    chain=laboratory_chain(next(c for c in app.chains if c.chain_id==risk.chain_id))
    # Preserve the legacy operator identity for the dedicated-wallet guard.
    payload=json.loads(args.approval.read_text()) if args.approval else {}
    if args.execute:
        approval,verified=release_preflight(args,risk,chain,deployment,candidate,payload)
    else:
        approval,verified=None,None
    store=Store(Path(app.data_dir)/"arbitrary.db")
    journal=OwnJournal(store,app.timezone)
    rpc=from_config(chain,app,store=store)
    rpc.max_attempts=1
    rpc.session_call_limit=args.rpc_limit
    try:
        if not args.execute:
            report=await validate_candidate(chain,app.policy,rpc,candidate,deployment)
            print(json.dumps({"validation":report,"signed":False,"broadcast":False,
                "warning":"Dry validation only; explicit reviewed release and two-party authority required"},indent=2))
            return
        # Reconcile all outstanding/history before touching any key. Never ignore ambiguity.
        await reconcile_own(journal,chain,rpc,max_intents=10)
        if journal.active(chain.chain_id):
            raise ValueError("outstanding own-capital transactions require recovery")
        if journal.halted():
            reason=store.get_state("own:emergency_stop",{"reason":"disabled_by_default"})["reason"]
            if not args.resume_authorized_intent or reason!="disabled_by_default":
                raise ValueError("stop requires explicit separate recovery; cannot auto-clear a safety halt")
        report=await validate_candidate(chain,app.policy,rpc,candidate,deployment)
        if not report.get("economically_eligible") or not report.get("snapshot_valid"):
            raise ValueError("fresh executable economics rejected; signer remains locked")
        # No key/password is read until all preflight gates above pass.
        password=getpass.getpass("Dedicated own-capital keystore password: ")
        signer=Signer.unlock(args.keystore,password)
        del password
        engine=OwnExecution(journal,rpc,chain,app.policy,risk,deployment,signer,production_release=True)
        if journal.halted():
            journal.resume(verified)
        result=await engine.execute(candidate,approval,payload["signatures"])
        print(json.dumps(result,indent=2))
    finally:
        await rpc.close()
        store.close()


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,default=Path("config/app.yaml"))
    for field in ("risk","deployment","candidate"):
        p.add_argument("--"+field,type=Path,required=True)
    p.add_argument("--approval",type=Path)
    p.add_argument("--keystore",type=Path)
    p.add_argument("--rpc-limit",type=int,choices=range(20,501),default=300)
    p.add_argument("--execute",action="store_true")
    p.add_argument("--release-reviewed",action="store_true")
    p.add_argument("--resume-authorized-intent",action="store_true")
    return p


if __name__=="__main__":
    asyncio.run(main(parser().parse_args()))
