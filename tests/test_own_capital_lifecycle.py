import copy
import json
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from eth_abi import encode
from eth_account import Account
from web3 import Web3

from flasharb.config import load_config
from flasharb.execution.signer import Signer
from flasharb.models import PricePoint, Policy, Quote, FeeEstimate
from flasharb.own_capital import accounting, lifecycle, risk as risk_module
from flasharb.own_capital.accounting import EXECUTED, TRANSFER, reconcile_own
from flasharb.own_capital.economics import evaluate_own_capital
from flasharb.own_capital.journal import OwnJournal, utc_day
from flasharb.own_capital.lifecycle import OwnExecution, intent_id, IsolatedExecutionRpc
from flasharb.own_capital.risk import CapitalRisk, OneTradeApproval, digest, verify_approval
from flasharb.own_capital.validation import Deployment, execution_tx
from flasharb.storage.db import Store
from test_market import route


class RPC:
    def __init__(self):
        self.methods=[]
        self.sent=[]
        self.latest,self.pending=0,0
        self.receipts={}
        self.visible=False
        self.send_error=False
        self.reorg=False
        self.balance=10**20
        self.head_block={"number":"0x64","hash":"0x"+"ab"*32,"timestamp":hex(int(time.time()))}

    async def assert_isolated_execution(self):
        pass

    async def check_chain(self,force=False):
        pass

    async def head(self,max_age):
        return self.head_block

    async def call(self,method,params):
        self.methods.append(method)
        if method == "eth_getTransactionCount":
            return hex(self.pending if params[1] == "pending" else self.latest)
        if method == "eth_sendRawTransaction":
            self.sent.append(params[0])
            if self.send_error:
                raise RuntimeError("private provider timeout")
            self.pending=1
            return "0x"+Web3.keccak(hexstr=params[0]).hex()
        if method == "eth_getBlockByNumber":
            return self.head_block | ({"hash":"0x"+"cd"*32} if self.reorg else {})
        if method == "eth_getBalance":
            return hex(self.balance)
        if method == "eth_call":
            return "0x"
        if method == "eth_estimateGas":
            return hex(21000)
        if method == "eth_getTransactionReceipt":
            return self.receipts.get(params[0])
        if method == "eth_getTransactionByHash":
            return {"hash":params[0]} if self.visible else None
        if method == "eth_getCode":
            return "0x123456"
        raise AssertionError(method)


@pytest.fixture
def setup(tmp_path,monkeypatch):
    owner,operator,reviewer=Account.create(),Account.create(),Account.create()
    chain=load_config(Path("config/app.yaml")).chains[0]
    chain.confirmations=2
    chain.operator=None
    r=route()
    risk=CapitalRisk(chain_id=chain.chain_id,operator=operator.address,funder=owner.address,
        asset=r.hops[0].token_in,approved_capital_raw=2_000_000,max_trade_raw=1_000_000,
        independent_reviewer=reviewer.address,security_review_digest="a"*64,enabled=True)
    chain.tokens[0].address=risk.asset
    deployment=Deployment(chain_id=chain.chain_id,executor="0x"+"cc"*20,
        codehash=Web3.keccak(hexstr="0x123456").hex(),funder=owner.address,operator=operator.address,
        merchant="0x"+"dd"*20,merchant_fee_bps=500,approved_principal_raw=2_000_000)
    candidate={"route":r.model_dump(mode="json"),"amount_in_raw":"1000000"}
    approval=OneTradeApproval(approval_id="b"*64,risk_digest=digest(risk),deployment_digest=digest(deployment),
        candidate_digest=digest(candidate),nonce=0,expires_at=int(time.time())+600,
        max_gas=200000,max_fee_per_gas=1_000_000_000,max_priority_fee=100_000_000,allow_cancel=True)
    def signatures(a=approval):
        return ["0x"+x.sign_message(a.message()).signature.hex() for x in (owner,reviewer)]
    store=Store(tmp_path/"own.db")
    journal=OwnJournal(store)
    rpc=RPC()
    calls=[]
    async def validator(chain,policy,rpc,candidate,deployment,intent_id=None):
        calls.append(intent_id)
        now=int(time.time())
        conversion=PricePoint(native_usd=2000,loan_usd=1,updated_at=now,loan_decimals=6)
        fees=FeeEstimate(gas_limit=100000,max_fee_per_gas=250_000_000,priority_fee=1_000_000,
            max_native_cost=25_000_000_000_000,expected_native_cost=25_000_000_000_000,components={})
        quote=Quote(route=r,amount_in=1_000_000,amount_out=2_000_000,block_number=100,
                    hop_outputs=[1_000_000,2_000_000])
        decision=evaluate_own_capital(quote,fees,conversion,policy,now,500)
        tx=execution_tx(deployment,r,quote.amount_in,quote.hop_outputs,decision.min_profit_token,
                        now+30,Web3.to_bytes(hexstr=intent_id))
        return {"economically_eligible":True,"snapshot_valid":True,"block":100,
            "block_hash":rpc.head_block["hash"],"block_timestamp":now,
            "capital":{"balance_raw":"2000000"},"quote":quote.model_dump(mode="json"),
            "fees":fees.model_dump(mode="json"),"economics":decision.model_dump(mode="json"),
            "execution":{"transaction":tx,"intent_id":intent_id,"deadline":now+30,
                "customer_minimum_raw":str(decision.min_profit_token),"prices":conversion.model_dump(mode="json")}}
    engine=OwnExecution(journal,rpc,chain,Policy(),risk,deployment,Signer(operator),validator=validator)
    monkeypatch.setattr(lifecycle,"prices",price_fixture)
    yield SimpleNamespace(engine=engine,journal=journal,rpc=rpc,risk=risk,deployment=deployment,
        candidate=candidate,approval=approval,signatures=signatures,store=store,chain=chain,
        calls=calls,owner=owner,operator=operator,reviewer=reviewer,validator=validator)
    store.close()


def activate(s):
    authorization=verify_approval(s.approval,s.signatures(),s.risk,s.deployment,s.candidate)
    s.journal.resume(authorization)


def test_disabled_and_emergency_defaults_are_persistent(setup):
    s=setup
    assert s.journal.halted()
    second=Store(s.store.path)
    assert OwnJournal(second).halted()
    second.close()
    assert not CapitalRisk(**{**s.risk.model_dump(),"enabled":False}).enabled


@pytest.mark.parametrize("mutation", ["candidate","deployment","risk","expiry","reviewer"])
def test_two_party_authorization_is_bound_to_exact_trade_context(setup,mutation):
    s=setup
    a=s.approval.model_copy(deep=True)
    sig=s.signatures()
    if mutation in ("candidate","deployment","risk"):
        setattr(a,mutation+"_digest","f"*64)
    elif mutation == "expiry":
        a.expires_at=int(time.time())-1
    else:
        sig=sig[:1]
    with pytest.raises(ValueError):
        verify_approval(a,sig,s.risk,s.deployment,s.candidate)


@pytest.mark.asyncio
async def test_signing_disabled_does_not_invoke_signer_or_broadcast(setup):
    s=setup
    s.engine.signer=None
    with pytest.raises(ValueError,match="disabled"):
        await s.engine.execute(s.candidate,s.approval,s.signatures())
    assert not s.rpc.sent and not s.journal.active()


@pytest.mark.asyncio
async def test_reserve_sign_durable_then_send_idempotently(setup):
    s=setup
    activate(s)
    result=await s.engine.execute(s.candidate,s.approval,s.signatures())
    assert result["status"]=="pending"
    id=result["intent_id"]
    assert len(s.calls)==2 and len(s.rpc.sent)==1
    assert s.journal.row(id)["nonce"]==0
    assert s.store.reserved()==Decimal("0.05")
    again=await s.engine.execute(s.candidate,s.approval,s.signatures())
    assert again["recovery_required"] and len(s.rpc.sent)==1
    assert len(s.store.rows("SELECT * FROM own_attempts"))==1
    assert oct(s.store.path.stat().st_mode & 0o777)=="0o600"


@pytest.mark.asyncio
async def test_ambiguous_send_restart_recovers_identical_raw_and_retains_holds(setup):
    s=setup
    activate(s)
    s.rpc.send_error=True
    first=await s.engine.execute(s.candidate,s.approval,s.signatures())
    assert first["status"]=="unknown" and s.store.reserved()>0
    second_store=Store(s.store.path)
    s.engine.journal=OwnJournal(second_store)
    s.rpc.send_error=False
    await s.engine.rebroadcast(first["intent_id"],s.approval,s.signatures())
    assert s.rpc.sent[0]==s.rpc.sent[1]
    assert len(second_store.rows("SELECT * FROM own_attempts"))==1
    second_store.close()


@pytest.mark.asyncio
async def test_cross_connection_nonce_lane_prevents_double_principal_or_signing(setup):
    s=setup
    activate(s)
    id=await s.engine.prepare(s.candidate,s.approval,s.signatures())
    other=Store(s.store.path)
    journal=OwnJournal(other)
    another=s.approval.model_copy(update={"approval_id":"e"*64})
    with pytest.raises(Exception):
        journal.reserve("0x"+"e"*64,s.risk,s.deployment,s.candidate,another,digest(another),0,1,Decimal("0.05"),2_000_000)
    assert s.journal.row(id)["status"]=="prepared"
    assert len(s.journal.active())==1
    other.close()


@pytest.mark.asyncio
async def test_abort_only_unsigned_verified_unused_nonce(setup):
    s=setup
    activate(s)
    id=await s.engine.prepare(s.candidate,s.approval,s.signatures())
    with pytest.raises(ValueError):
        s.journal.abort_unsigned(id,1,1)
    s.journal.abort_unsigned(id,0,0)
    assert s.store.reserved()==0
    assert s.journal.row(id)["status"]=="aborted_unsigned"


@pytest.mark.asyncio
async def test_stop_persists_and_prevents_rebroadcast_without_releasing_holds(setup):
    s=setup
    activate(s)
    result=await s.engine.execute(s.candidate,s.approval,s.signatures())
    s.journal.stop()
    with pytest.raises(ValueError,match="stop"):
        await s.engine.rebroadcast(result["intent_id"],s.approval,s.signatures())
    assert s.store.reserved()>0 and len(s.rpc.sent)==1


@pytest.mark.asyncio
async def test_nonce_changed_before_signing_retains_unsigned_hold(setup):
    s=setup
    activate(s)
    original=s.engine.validator
    async def change(*args,**kwargs):
        result=await original(*args,**kwargs)
        if len(s.calls)==2:
            s.rpc.latest=1
        return result
    s.engine.validator=change
    with pytest.raises(ValueError,match="nonce changed"):
        await s.engine.execute(s.candidate,s.approval,s.signatures())
    assert not s.rpc.sent and s.store.reserved()>0


@pytest.mark.asyncio
async def test_replacement_tracks_both_hashes_same_nonce_and_cancellation(setup):
    s=setup
    activate(s)
    first=await s.engine.execute(s.candidate,s.approval,s.signatures())
    replacement=await s.engine.replace(first["intent_id"],s.approval,s.signatures(),300_000_000,2_000_000,cancel=True)
    assert replacement["tx_hash"]!=first["tx_hash"]
    attempts=s.store.rows("SELECT * FROM own_attempts ORDER BY created")
    assert [a["kind"] for a in attempts]==["trade","cancel"]
    assert all(json.loads(a["payload"])["nonce"]==0 for a in attempts)
    assert json.loads(attempts[1]["payload"])["data"]=="0x"
    assert s.store.reserved()>=Decimal("0.05")


@pytest.mark.asyncio
async def test_replacement_cannot_escape_fee_authority(setup):
    s=setup
    activate(s)
    first=await s.engine.execute(s.candidate,s.approval,s.signatures())
    with pytest.raises(ValueError,match="approval"):
        await s.engine.replace(first["intent_id"],s.approval,s.signatures(),2_000_000_000,2_000_000,cancel=True)
    assert len(s.rpc.sent)==1


def topic(address):
    return "0x"+address.removeprefix("0x").lower().zfill(64)


def receipt(s,id,success=True,customer=950000,merchant=50000):
    attempt=s.store.rows("SELECT * FROM own_attempts WHERE intent_id=? ORDER BY created",(id,))[0]
    d=s.deployment
    logs=[]
    if success:
        logs=[{"address":d.executor,"topics":[EXECUTED,id,topic(s.risk.asset),topic(d.funder)],
                "data":"0x"+encode(["uint256"]*3,[1_000_000,customer,merchant]).hex()}]
        for source,target,n in [(d.funder,d.executor,1_000_000),(d.executor,d.funder,1_000_000+customer),
                                 (d.executor,d.merchant,merchant)]:
            logs.append({"address":s.risk.asset,"topics":[TRANSFER,topic(source),topic(target)],
                         "data":"0x"+encode(["uint256"],[n]).hex()})
    return {"transactionHash":attempt["hash"],"from":d.operator,"to":d.executor,
        "blockNumber":"0x64","blockHash":s.rpc.head_block["hash"],"status":hex(int(success)),
        "gasUsed":hex(10000),"effectiveGasPrice":hex(100_000_000),"logs":logs}


async def price_fixture(*args):
    return PricePoint(native_usd=2000,loan_usd=1,loan_decimals=6,updated_at=int(time.time()))


@pytest.mark.asyncio
@pytest.mark.parametrize("success",[True,False])
async def test_canonical_receipts_provisional_then_final_actual_pnl(setup,monkeypatch,success):
    s=setup
    activate(s)
    submitted=await s.engine.execute(s.candidate,s.approval,s.signatures())
    id=submitted["intent_id"]
    s.rpc.receipts[submitted["tx_hash"]]=receipt(s,id,success)
    monkeypatch.setattr(accounting,"prices",price_fixture)
    first=await reconcile_own(s.journal,s.chain,s.rpc)
    assert first[0]["status"]=="provisional" and s.store.reserved()>0
    assert not s.journal.performance()["trades"]
    s.rpc.head_block["number"]="0x65"
    second=await reconcile_own(s.journal,s.chain,s.rpc)
    assert second[0]["status"]==("confirmed" if success else "reverted")
    assert s.store.reserved()==0
    pnl=s.journal.performance()["trades"][0]
    assert pnl["gas_native_wei"]=="1000000000000"
    assert Decimal(pnl["net_usd_conservative"])==(Decimal("0.948") if success else Decimal("-0.002"))
    assert pnl["principal_returned_raw"]==("1000000" if success else "0")


@pytest.mark.asyncio
async def test_unknown_nonce_consumption_and_drops_never_free_principal(setup):
    s=setup
    activate(s)
    submitted=await s.engine.execute(s.candidate,s.approval,s.signatures())
    s.rpc.latest=0
    dropped=await reconcile_own(s.journal,s.chain,s.rpc,drop_after=0)
    assert dropped[0]["status"]=="dropped_unknown" and s.store.reserved()>0
    s.rpc.latest=1
    unknown=await reconcile_own(s.journal,s.chain,s.rpc)
    assert unknown[0]["status"]=="quarantined" and s.journal.halted()
    assert s.store.reserved()>0 and s.journal.row(submitted["intent_id"])


@pytest.mark.asyncio
async def test_reorg_reopens_finalized_hold_and_halts(setup,monkeypatch):
    s=setup
    activate(s)
    submitted=await s.engine.execute(s.candidate,s.approval,s.signatures())
    id=submitted["intent_id"]
    s.rpc.receipts[submitted["tx_hash"]]=receipt(s,id)
    s.rpc.head_block["number"]="0x65"
    monkeypatch.setattr(accounting,"prices",price_fixture)
    await reconcile_own(s.journal,s.chain,s.rpc)
    assert s.store.reserved()==0
    s.rpc.reorg=True
    result=await reconcile_own(s.journal,s.chain,s.rpc)
    assert result[0]["status"]=="reorged" and s.store.reserved()>0 and s.journal.halted()
    assert not s.journal.performance()["trades"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad",["intent","principal","transfers","duplicate"])
async def test_manipulated_receipt_blocks_settlement(setup,monkeypatch,bad):
    s=setup
    activate(s)
    submitted=await s.engine.execute(s.candidate,s.approval,s.signatures())
    data=receipt(s,submitted["intent_id"])
    if bad=="intent":
        data["logs"][0]["topics"][1]="0x"+"00"*32
    elif bad=="principal":
        data["logs"][0]["data"]="0x"+encode(["uint256"]*3,[999,950000,50000]).hex()
    elif bad=="duplicate":
        data["logs"].append(copy.deepcopy(data["logs"][0]))
    else:
        data["logs"].pop()
    s.rpc.receipts[submitted["tx_hash"]]=data
    monkeypatch.setattr(accounting,"prices",price_fixture)
    result=await reconcile_own(s.journal,s.chain,s.rpc)
    assert result[0]["status"]=="accounting_blocked" and s.journal.halted() and s.store.reserved()>0


def test_rpc_local_scope_rejects_public_or_ambiguous_endpoints():
    for endpoint in ("https://example.test/key","http://127.0.0.1","http://127.0.0.1.evil:8545"):
        with pytest.raises(ValueError):
            IsolatedExecutionRpc(endpoint,1)


def test_budget_reservations_share_existing_global_daily_spend_and_rollover(setup):
    s=setup
    activate(s)
    s.store.reserve("legacy",1,Decimal("0.98"),Decimal(1),Decimal(1),utc_day())
    with pytest.raises(ValueError,match="budget"):
        s.journal.reserve(intent_id(s.approval),s.risk,s.deployment,s.candidate,s.approval,digest(s.approval),
            0,1,Decimal("0.05"),2_000_000)
    assert not s.journal.active()


@pytest.mark.asyncio
async def test_rebroadcast_cannot_send_after_authority_expires_during_nonce_reads(setup,monkeypatch):
    s=setup
    activate(s)
    result=await s.engine.execute(s.candidate,s.approval,s.signatures())
    clock=SimpleNamespace(now=int(time.time()))
    timer=SimpleNamespace(time=lambda:clock.now)
    monkeypatch.setattr(lifecycle,"time",timer)
    monkeypatch.setattr(risk_module,"time",timer)
    original=s.rpc.call
    async def slow_nonce(method,params):
        value=await original(method,params)
        if method=="eth_getTransactionCount" and params[1]=="pending":
            clock.now=s.approval.expires_at+1
        return value
    s.rpc.call=slow_nonce
    with pytest.raises(ValueError,match="expired"):
        await s.engine.rebroadcast(result["intent_id"],s.approval,s.signatures())
    assert len(s.rpc.sent)==1 and s.store.reserved()>0


@pytest.mark.asyncio
async def test_risk_cannot_raise_existing_lower_configured_gas_budget(setup):
    s=setup
    activate(s)
    s.engine.policy=Policy(max_tx_usd=Decimal("0.05"))
    with pytest.raises(ValueError,match="cannot weaken"):
        await s.engine.guard()
    assert not s.rpc.sent


@pytest.mark.asyncio
async def test_already_pending_intent_is_not_simulated_or_broadcast_twice(setup):
    s=setup
    activate(s)
    first=await s.engine.execute(s.candidate,s.approval,s.signatures())
    s.rpc.visible=True
    original=s.rpc.call
    async def pending_state(method,params):
        if method=="eth_call":
            raise ValueError("intent already used in pending state")
        return await original(method,params)
    s.rpc.call=pending_state
    recovered=await s.engine.rebroadcast(first["intent_id"],s.approval,s.signatures())
    assert recovered["already_known"] and recovered["reconciliation_required"]
    assert len(s.rpc.sent)==1 and s.store.reserved()>0


@pytest.mark.asyncio
async def test_configured_merchant_agreement_cannot_be_silently_removed(setup):
    s=setup
    activate(s)
    s.engine.deployment=s.deployment.model_copy(update={"merchant_fee_bps":0})
    with pytest.raises(ValueError,match="merchant share"):
        await s.engine.guard()
    assert not s.rpc.sent


def test_onchain_trade_deadline_cannot_exceed_approval(setup):
    s=setup
    report={"fees":{"gas_limit":1,"max_fee_per_gas":1,"priority_fee":0},
        "economics":{"gas_usd":"0.001"},"execution":{"deadline":s.approval.expires_at+1}}
    with pytest.raises(ValueError,match="exceeds approved"):
        s.engine._bound(report,s.approval)


@pytest.mark.asyncio
async def test_private_submission_policy_never_falls_back_to_public(setup):
    s=setup
    activate(s)
    s.chain.submission="private"
    with pytest.raises(ValueError,match="no public fallback"):
        await s.engine.guard()
    assert not s.rpc.sent
