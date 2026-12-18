"""Own-capital lifecycle. Disabled by default; no live CLI or automatic unlock.

Applications must supply an offline signer, fresh two-party single-trade approval,
and independently reviewed risk policy. This module never unlocks a keystore.
"""
import json
import time
from decimal import Decimal
from urllib.parse import urlparse

from eth_account import Account
from eth_account.typed_transactions import TypedTransaction
from hexbytes import HexBytes
from web3 import Web3

from ..market.rpc import RpcClient
from ..market.prices import prices, price_bounds, validate_price_point
from ..models import PricePoint, Quote, FeeEstimate
from .economics import evaluate_own_capital
from .economics import validate_lab_policy
from .journal import TERMINAL
from .risk import verify_approval
from .validation import validate_candidate


def intent_id(approval):
    return "0x" + Web3.keccak(text="own-capital-v1:"+approval.approval_id).hex()


class IsolatedExecutionRpc(RpcClient):
    """Only loopback Anvil may use the local test execution capability."""
    def __init__(self,url,chain_id,**kwargs):
        endpoint = urlparse(url)
        if endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1","localhost") or not endpoint.port:
            raise ValueError("isolated execution requires explicit loopback Anvil port")
        super().__init__(url,chain_id,**kwargs)

    async def assert_isolated_execution(self):
        await self.check_chain(force=True)
        version = await self.call("web3_clientVersion",[])
        info = await self.call("anvil_nodeInfo",[])
        if "anvil" not in str(version).lower() or not isinstance(info,dict) or "currentBlockNumber" not in info:
            raise ValueError("isolated Anvil identity unavailable")


def verify_signed_envelope(raw, expected, operator):
    """Do not trust a signer to return bytes for the transaction it was given."""
    if Account.recover_transaction(raw).lower() != operator.lower():
        raise ValueError("signed sender mismatch")
    parsed = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
    for field in ("chainId","nonce","gas","maxFeePerGas","maxPriorityFeePerGas","value","type"):
        if parsed.get(field) != expected[field]:
            raise ValueError("signed envelope mismatch")
    if (bytes(parsed["to"]) != bytes.fromhex(expected["to"][2:])
            or bytes(parsed["data"]) != bytes.fromhex(expected["data"][2:])
            or parsed.get("accessList",()) not in ((),[])):
        raise ValueError("signed calldata or recipient mismatch")
    return "0x"+Web3.keccak(raw).hex()


class OwnExecution:
    def __init__(self,journal,rpc,chain,policy,risk,deployment,signer=None,
                 production_release=False,validator=validate_candidate):
        self.journal,self.rpc,self.chain,self.policy = journal,rpc,chain,policy
        self.risk,self.deployment,self.signer = risk,deployment,signer
        self.production_release,self.validator = production_release,validator

    async def guard(self):
        validate_lab_policy(self.policy)
        if not self.risk.enabled or not self.signer:
            raise ValueError("own-capital signing disabled")
        if (self.risk.max_loss_usd>self.policy.max_tx_usd
                or self.risk.network_daily_usd>self.policy.daily_usd
                or self.risk.global_daily_usd>self.policy.global_daily_usd):
            raise ValueError("risk cannot weaken configured policy budgets")
        if self.signer.address.lower() != self.risk.operator.lower():
            raise ValueError("dedicated signer identity mismatch")
        if self.deployment.merchant_fee_bps != self.chain.merchant_fee_bps:
            raise ValueError("merchant share differs from configured agreement")
        if self.chain.submission == "private":
            raise ValueError("own-capital private submission requires review; no public fallback")
        if hasattr(self.rpc,"assert_isolated_execution"):
            await self.rpc.assert_isolated_execution()
        else:
            if not self.production_release or not all((self.risk.dedicated_wallet_reviewed,
                self.risk.token_behavior_reviewed,self.risk.independent_security_reviewed,
                self.risk.fee_hard_cap_reviewed)):
                raise ValueError("independent production release and reviews required")
            # The present OP estimator cannot guarantee the requested hard USD fee cap.
            if self.chain.fee_model == "op":
                raise ValueError("op total fee hard cap unproven")
            if self.chain.operator and self.chain.operator.lower() == self.risk.operator.lower():
                raise ValueError("production worker operator cannot be reused")
            await self.rpc.check_chain(force=True)
        if self.journal.halted():
            raise ValueError("emergency stop active")

    async def nonces(self):
        latest = int(await self.rpc.call("eth_getTransactionCount",[self.risk.operator,"latest"]),16)
        pending = int(await self.rpc.call("eth_getTransactionCount",[self.risk.operator,"pending"]),16)
        return latest,pending

    def authority(self,approval,signatures,candidate):
        return verify_approval(approval,signatures,self.risk,self.deployment,candidate)

    async def prepare(self,candidate,approval,signatures):
        authorization = self.authority(approval,signatures,candidate)
        await self.guard()
        id = intent_id(approval)
        existing = self.journal.row(id)
        if existing:
            if existing["candidate"] != json.dumps(candidate,sort_keys=True):
                raise ValueError("intent identity collision")
            return id
        report = await self.validator(self.chain,self.policy,self.rpc,candidate,self.deployment,intent_id=id)
        self._eligible(report)
        latest,pending = await self.nonces()
        if latest != pending or latest != approval.nonce:
            raise ValueError("unresolved or unapproved nonce")
        self._bound(report,approval)
        self.journal.reserve(id,self.risk,self.deployment,candidate,approval,authorization,latest,
            report["fees"]["max_native_cost"],report["economics"]["gas_usd"],
            int(report["capital"]["balance_raw"]))
        return id

    @staticmethod
    def _eligible(report):
        if not report.get("economically_eligible") or not report.get("snapshot_valid") or not report.get("execution"):
            raise ValueError("fresh executable economic validation required")

    def _bound(self,report,approval):
        fees = report["fees"]
        if (fees["gas_limit"] > approval.max_gas or fees["max_fee_per_gas"] > approval.max_fee_per_gas
                or fees["priority_fee"] > approval.max_priority_fee
                or Decimal(report["economics"]["gas_usd"]) > self.risk.max_loss_usd):
            raise ValueError("gas exceeds authorized envelope or loss limit")
        if report["execution"]["deadline"] <= int(time.time()) + 3:
            raise ValueError("insufficient signing deadline")
        if report["execution"]["deadline"] > approval.expires_at:
            raise ValueError("execution deadline exceeds approved authority")

    def _envelope(self,report,nonce):
        fees = report["fees"]
        tx = dict(report["execution"]["transaction"])
        tx.pop("from",None)
        tx.update(type=2,chainId=self.risk.chain_id,nonce=nonce,value=0,
                  gas=fees["gas_limit"],maxFeePerGas=fees["max_fee_per_gas"],
                  maxPriorityFeePerGas=fees["priority_fee"])
        return tx

    def _persist_signed(self,id,tx,kind,report,approval):
        with self.journal.store.atomic():
            if self.journal.halted() or approval.expires_at <= int(time.time()):
                raise ValueError("stopped or expired before signing")
            self._bound(report,approval)
            if tx["maxPriorityFeePerGas"]>tx["maxFeePerGas"]:
                raise ValueError("invalid EIP1559 fee envelope")
            now = int(time.time())
            if now-int(report["block_timestamp"]) > self.chain.max_head_age:
                raise ValueError("validation snapshot expired before signing")
            validate_price_point(PricePoint.model_validate(report["execution"]["prices"]),now,self.policy.price_max_age)
            gas_usd = Decimal(report["economics"]["gas_usd"])
            self.journal.store.reserve("own:"+id,self.risk.chain_id,gas_usd,
                self.risk.network_daily_usd,self.risk.global_daily_usd,self.journal.day())
            # Offline CPU operation while holding the cross-process lane lock. No send until COMMIT.
            signed = self.signer.sign_transaction(tx)
            raw = bytes(signed.raw_transaction)
            hash = verify_signed_envelope(raw,tx,self.risk.operator)
            self.journal.store.db.execute("INSERT INTO own_attempts VALUES(?,?,?,?,?,?)",
                (hash,id,"0x"+raw.hex(),json.dumps(tx),kind,time.time()))
            self.journal.update(id,"signed",payload=json.dumps(tx),metadata=json.dumps(report),
                gas_native=str(max(int(self.journal.row(id)["gas_native"]),report["fees"]["max_native_cost"])),
                gas_usd=str(max(Decimal(self.journal.row(id)["gas_usd"]),gas_usd)))
        return hash

    async def _last_simulation(self,report,tx):
        canonical = await self.rpc.call("eth_getBlockByNumber",[hex(report["block"]),False])
        if not canonical or canonical["hash"] != report["block_hash"]:
            raise ValueError("pre-signing canonical block changed")
        native = int(await self.rpc.call("eth_getBalance",[self.risk.operator,"pending"]),16)
        point = PricePoint.model_validate(report["execution"]["prices"])
        if (Decimal(native-report["fees"]["max_native_cost"])*price_bounds(point)["native_usd_lower"]
                /10**18 < self.policy.low_balance_usd):
            raise ValueError("pre-signing native reserve insufficient")
        await self.rpc.call("eth_call",[{"from":self.risk.operator,**tx},"pending"])

    async def execute(self,candidate,approval,signatures):
        id = intent_id(approval)
        row = self.journal.row(id)
        if row and row["status"] in TERMINAL:
            return {"intent_id":id,"status":row["status"]}
        await self.prepare(candidate,approval,signatures)
        row = self.journal.row(id)
        if row["status"] != "prepared":
            return {"intent_id":id,"status":row["status"],"recovery_required":True}
        # Full identity/route/quote/prices/balance/allowance/gas validation again immediately before signing.
        report = await self.validator(self.chain,self.policy,self.rpc,candidate,self.deployment,intent_id=id)
        self._eligible(report)
        latest,pending = await self.nonces()
        if latest != pending or latest != row["nonce"]:
            raise ValueError("nonce changed before signing")
        await self.guard()
        self.authority(approval,signatures,candidate)
        tx = self._envelope(report,row["nonce"])
        await self._last_simulation(report,tx)
        with self.journal.store.atomic():
            if self.journal.row(id)["status"] != "prepared":
                raise ValueError("intent already signed by another process")
            self._persist_signed(id,tx,"trade",report,approval)
        return await self.rebroadcast(id,approval,signatures)

    async def rebroadcast(self,id,approval,signatures):
        row = self.journal.row(id)
        if not row or row["status"] not in ("signed","broadcasting","unknown","pending","dropped_unknown"):
            raise ValueError("intent not recoverable for broadcast")
        candidate = json.loads(row["candidate"])
        self.authority(approval,signatures,candidate)
        if row["approval"] != approval.model_dump_json():
            raise ValueError("recovery approval mismatch")
        await self.guard()
        attempts = self.journal.store.rows("SELECT * FROM own_attempts WHERE intent_id=? ORDER BY created DESC",(id,))
        if not attempts:
            raise ValueError("no durable signed transaction")
        attempt = attempts[0]
        if attempt["kind"] == "trade" and json.loads(row["metadata"])["execution"]["deadline"] <= int(time.time())+3:
            raise ValueError("expired trade; reconcile or authorize cancellation")
        latest,pending = await self.nonces()
        if latest > row["nonce"]:
            raise ValueError("nonce consumed; reconciliation required")
        known=await self.rpc.call("eth_getTransactionByHash",[attempt["hash"]])
        if known is not None:
            if not isinstance(known,dict) or known.get("hash","").lower()!=attempt["hash"].lower():
                raise ValueError("known transaction identity mismatch")
            # Pending state may already contain this exact execution. Do not
            # simulate executing its used intent a second time or send it again.
            with self.journal.store.atomic():
                current=self.journal.row(id)
                if current["status"] not in TERMINAL and current["status"]!="provisional":
                    self.journal.update(id,"pending")
            return {"intent_id":id,"tx_hash":attempt["hash"],
                    "status":self.journal.row(id)["status"],"already_known":True,
                    "reconciliation_required":True}
        report=json.loads(row["metadata"])
        await self._last_simulation(report,json.loads(attempt["payload"]))
        with self.journal.store.atomic():
            current = self.journal.row(id)
            if self.journal.halted() or current["status"] not in ("signed","broadcasting","unknown","pending","dropped_unknown"):
                raise ValueError("stopped before broadcast")
            self.authority(approval,signatures,candidate)
            self._bound(report,approval)
            validate_price_point(PricePoint.model_validate(report["execution"]["prices"]),
                                 int(time.time()),self.policy.price_max_age)
            self.journal.update(id,"broadcasting")
        try:
            hash = await self.rpc.call("eth_sendRawTransaction",[attempt["raw_tx"]])
            status = "pending" if hash.lower() == attempt["hash"].lower() else "unknown"
        except Exception:
            status = "unknown"  # Ambiguity retains all reservations and blocks a new nonce.
        with self.journal.store.atomic():
            if self.journal.row(id)["status"] == "broadcasting":
                self.journal.update(id,status)
        return {"intent_id":id,"tx_hash":attempt["hash"],"status":self.journal.row(id)["status"]}

    def renew_recovery_authority(self,id,approval,signatures):
        row = self.journal.row(id)
        if not row or row["status"] in TERMINAL or intent_id(approval) != id or approval.nonce != row["nonce"]:
            raise ValueError("cannot renew this intent")
        approved_digest = self.authority(approval,signatures,json.loads(row["candidate"]))
        with self.journal.store.atomic():
            self.journal.store.db.execute("UPDATE own_intents SET approval=? WHERE id=?",(approval.model_dump_json(),id))
            self.journal.store.db.execute("UPDATE own_approvals SET digest=? WHERE intent_id=?",(approved_digest,id))
            self.journal.event(id,"recovery_authority_renewed",{"approval_digest":approved_digest})

    async def replace(self,id,approval,signatures,max_fee,priority_fee,cancel=False):
        row = self.journal.row(id)
        if not row or row["status"] not in ("signed","unknown","pending","dropped_unknown"):
            raise ValueError("intent not replaceable")
        candidate = json.loads(row["candidate"])
        self.authority(approval,signatures,candidate)
        if row["approval"] != approval.model_dump_json() or (cancel and not approval.allow_cancel):
            raise ValueError("replacement not authorized")
        await self.guard()
        latest,_ = await self.nonces()
        if latest > row["nonce"]:
            raise ValueError("nonce consumed; reconcile")
        tx = json.loads(row["payload"])
        original_payload = row["payload"]
        if max_fee < tx["maxFeePerGas"]*110//100+1 or priority_fee < tx["maxPriorityFeePerGas"]*110//100+1:
            raise ValueError("replacement must increase both fee caps")
        if max_fee > approval.max_fee_per_gas or priority_fee > approval.max_priority_fee:
            raise ValueError("replacement exceeds approval")
        # Refresh all trade checks. Cancellation moves zero value and cannot spend principal.
        report = (json.loads(row["metadata"]) if cancel else await self.validator(
            self.chain,self.policy,self.rpc,candidate,self.deployment,intent_id=id))
        if not cancel:
            self._eligible(report)
            fresh = self._envelope(report,row["nonce"])
            # Preserve exact immutable trade calldata across replacements; revalidate it with eth_call.
            await self.rpc.call("eth_call",[{"from":self.risk.operator,**tx},"latest"])
            if fresh["to"].lower() != tx["to"].lower():
                raise ValueError("replacement executor changed")
            tx["gas"] = max(tx["gas"],fresh["gas"])
            fresh_prices = report["execution"]["prices"]
            report["execution"] = json.loads(row["metadata"])["execution"]
            report["execution"]["prices"] = fresh_prices
        else:
            head = await self.rpc.head(self.chain.max_head_age)
            block,timestamp = int(head["number"],16),int(head["timestamp"],16)
            loan = next(t for t in self.chain.tokens if t.address.lower() == self.risk.asset.lower())
            conversion = await prices(self.chain,self.rpc,loan,block,timestamp,self.policy.price_max_age)
            report.update(block=block,block_hash=head["hash"],block_timestamp=timestamp)
            report["execution"]["prices"] = conversion.model_dump(mode="json")
            report["economics"]["valuation"] = {k:str(v) for k,v in price_bounds(conversion).items()}
            tx.update(to=self.risk.operator,data="0x")
            estimate = int(await self.rpc.call("eth_estimateGas",[{"from":self.risk.operator,**tx},hex(block)]),16)
            tx["gas"] = (estimate*125+99)//100
        tx.update(maxFeePerGas=max_fee,maxPriorityFeePerGas=priority_fee)
        # Production OP is blocked; EVM/Arbitrum estimates include posting gas in gas units.
        native = tx["gas"]*max_fee
        valuation = report["economics"]["valuation"]
        usd = Decimal(native)*Decimal(valuation["native_usd_upper"])/10**18
        report["fees"].update(gas_limit=tx["gas"],max_fee_per_gas=max_fee,priority_fee=priority_fee,max_native_cost=native)
        report["fees"].update(expected_native_cost=native,components={"replacement_execution_max":native})
        report["economics"]["gas_usd"] = str(usd)
        if cancel:
            report["execution"]["deadline"] = approval.expires_at
        else:
            fees = FeeEstimate.model_validate(report["fees"])
            decision = evaluate_own_capital(Quote.model_validate(report["quote"]),fees,
                PricePoint.model_validate(report["execution"]["prices"]),self.policy,int(time.time()),
                self.deployment.merchant_fee_bps)
            if not decision.eligible or int(report["execution"]["customer_minimum_raw"]) < decision.min_profit_token:
                raise ValueError("replacement no longer clears original signed profit minimum")
            report["economics"] = decision.model_dump(mode="json")
        report["execution"]["transaction"] = {"from":self.risk.operator,**tx}
        self.authority(approval,signatures,candidate)
        await self._last_simulation(report,tx)
        with self.journal.store.atomic():
            current = self.journal.row(id)
            if current["payload"] != original_payload or current["status"] not in ("signed","unknown","pending","dropped_unknown"):
                raise ValueError("replacement state changed concurrently")
            self._persist_signed(id,tx,"cancel" if cancel else "trade",report,approval)
        return await self.rebroadcast(id,approval,signatures)
