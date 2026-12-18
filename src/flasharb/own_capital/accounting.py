"""Canonical own-capital receipts and exact token/native deltas, conservatively USD-valued."""
import json
import time
from decimal import Decimal

from eth_abi import decode
from web3 import Web3

from ..execution.fees import actual_cost
from ..market.prices import prices, price_bounds
from .journal import utc_day
from .validation import Deployment


EXECUTED = "0x"+Web3.keccak(text="Executed(bytes32,address,address,uint256,uint256,uint256)").hex()
TRANSFER = "0x"+Web3.keccak(text="Transfer(address,address,uint256)").hex()


def _topic_address(value):
    if len(value.removeprefix("0x")) != 64 or int(value[2:26],16) != 0:
        raise ValueError("malformed address topic")
    return "0x"+value[-40:].lower()


def token_accounting(receipt,row,deployment):
    logs = receipt.get("logs",[])
    events = [x for x in logs if x["address"].lower() == deployment.executor.lower()
              and x.get("topics") and x["topics"][0].lower() == EXECUTED.lower()]
    if len(events) != 1 or len(events[0]["topics"]) != 4:
        raise ValueError("exactly one own-capital event required")
    event = events[0]
    topics = event["topics"]
    if (topics[1].lower().removeprefix("0x") != row["id"].lower().removeprefix("0x")
            or _topic_address(topics[2]) != row["asset"].lower()
            or _topic_address(topics[3]) != row["funder"].lower()):
        raise ValueError("own execution identity mismatch")
    principal,customer,merchant = decode(["uint256"]*3,bytes.fromhex(event["data"][2:]))
    if (principal != int(row["principal"]) or customer <= 0
            or merchant != (customer+merchant)*deployment.merchant_fee_bps//10000):
        raise ValueError("own execution principal or merchant mismatch")
    minimum = int(json.loads(row["metadata"])["execution"]["customer_minimum_raw"])
    if customer < minimum:
        raise ValueError("customer profit below signed minimum")
    executor,funder,merchant_address = deployment.executor.lower(),row["funder"],deployment.merchant.lower()
    paid_in,paid_back,paid_merchant = 0,0,0
    for log in logs:
        if log["address"].lower() != row["asset"] or not log.get("topics") or log["topics"][0].lower() != TRANSFER.lower():
            continue
        if len(log["topics"]) != 3:
            raise ValueError("malformed transfer event")
        source,target = map(_topic_address,log["topics"][1:])
        amount = decode(["uint256"],bytes.fromhex(log["data"][2:]))[0]
        if source == funder and target == executor:
            paid_in += amount
        if source == executor and target == funder:
            paid_back += amount
        if source == executor and target == merchant_address and merchant_address != funder:
            paid_merchant += amount
    if (paid_in != principal or paid_back != principal+customer+(merchant if merchant_address == funder else 0)
            or paid_merchant != (merchant if merchant_address != funder else 0)):
        raise ValueError("principal and payout transfer deltas mismatch")
    return {"principal_spent_raw":str(principal),"principal_returned_raw":str(principal),
            "customer_profit_raw":str(customer),"merchant_raw":str(merchant)}


async def reconcile_own(journal,chain,rpc,max_intents=10,drop_after=300):
    if not 1 <= max_intents <= 20:
        raise ValueError("bounded reconciliation required")
    await rpc.check_chain(force=True)
    head = await rpc.head(chain.max_head_age)
    height = int(head["number"],16)
    # Audit finalized rows as well: a late reorg must restore holds and halt signing.
    rows = journal.store.rows("SELECT * FROM own_intents WHERE chain_id=? ORDER BY CASE WHEN status IN ('confirmed','reverted','cancelled','aborted_unsigned') THEN 1 ELSE 0 END,updated LIMIT ?",
                              (chain.chain_id,max_intents))
    outcomes = []
    for row in rows:
        id = row["id"]
        if row["status"] == "aborted_unsigned":
            continue
        try:
            if row["receipt"]:
                old = json.loads(row["receipt"])
                canonical = await rpc.call("eth_getBlockByNumber",[old["blockNumber"],False])
                if not canonical or canonical["hash"].lower() != old["blockHash"].lower():
                    with journal.store.atomic():
                        journal.stop("own_receipt_reorg")
                        journal.store.reopen("own:"+id)
                        journal.update(id,"reorged",receipt=None,pnl=None)
                    outcomes.append({"intent_id":id,"status":"reorged"})
                    continue
            attempts = journal.store.rows("SELECT * FROM own_attempts WHERE intent_id=? ORDER BY created",(id,))
            found,winning = None,None
            visible = False
            for attempt in attempts:
                receipt = await rpc.call("eth_getTransactionReceipt",[attempt["hash"]])
                if receipt:
                    found,winning = receipt,attempt
                    break
                visible |= bool(await rpc.call("eth_getTransactionByHash",[attempt["hash"]]))
            if not found:
                latest = int(await rpc.call("eth_getTransactionCount",[row["operator"],"latest"]),16)
                if latest > row["nonce"]:
                    journal.stop("nonce_consumed_by_unidentified_transaction")
                    journal.update(id,"quarantined")
                elif attempts:
                    status = "pending" if visible else ("dropped_unknown" if time.time()-max(a["created"] for a in attempts) > drop_after else "unknown")
                    journal.update(id,status)
                outcomes.append({"intent_id":id,"status":journal.row(id)["status"]})
                continue
            tx = json.loads(winning["payload"])
            if (found["transactionHash"].lower() != winning["hash"].lower()
                    or found["from"].lower() != row["operator"]
                    or found["to"].lower() != tx["to"].lower()):
                raise ValueError("receipt sender recipient or hash mismatch")
            canonical = await rpc.call("eth_getBlockByNumber",[found["blockNumber"],False])
            if not canonical or canonical["hash"].lower() != found["blockHash"].lower():
                raise ValueError("receipt not canonical")
            deployment = Deployment.model_validate_json(row["deployment"])
            code = await rpc.call("eth_getCode",[deployment.executor,found["blockNumber"]])
            if Web3.keccak(hexstr=code).hex().removeprefix("0x").lower() != deployment.codehash.removeprefix("0x").lower():
                raise ValueError("receipt-block executor code mismatch")
            success = int(found["status"],16) == 1
            cancelled = winning["kind"] == "cancel"
            tokens = (token_accounting(found,row,deployment) if success and not cancelled else
                      {"principal_spent_raw":"0","principal_returned_raw":"0","customer_profit_raw":"0","merchant_raw":"0"})
            native_cost = await actual_cost(found,chain,rpc)
            block = int(found["blockNumber"],16)
            timestamp = int(canonical["timestamp"],16)
            loan = next(t for t in chain.tokens if t.address.lower() == row["asset"])
            conversion = await prices(chain,rpc,loan,block,timestamp,300)
            bounds = price_bounds(conversion)
            customer,merchant = int(tokens["customer_profit_raw"]),int(tokens["merchant_raw"])
            gas_usd = Decimal(native_cost)*conversion.native_usd/10**18
            gas_upper = Decimal(native_cost)*bounds["native_usd_upper"]/10**18
            profit_usd = Decimal(customer)*conversion.loan_usd/10**loan.decimals
            profit_lower = Decimal(customer)*bounds["loan_usd_lower"]/10**loan.decimals
            finalized = height-block+1 >= chain.confirmations
            pnl = {**tokens,"tx_hash":winning["hash"],"intent_id":id,"nonce":row["nonce"],
                "gas_native_wei":str(native_cost),"gas_usd":str(gas_usd),"gas_usd_upper":str(gas_upper),
                "merchant_usd":str(Decimal(merchant)*conversion.loan_usd/10**loan.decimals),
                "net_usd":str(profit_usd-gas_usd),"net_usd_conservative":str(profit_lower-gas_upper),
                "valuation_timestamp":timestamp,"valuation_block":block,"day_utc":utc_day(timestamp),
                "budget_day":journal.day(timestamp),"budget_timezone":journal.timezone,
                "finalized":finalized,"realized_profitable":finalized and success and profit_lower>gas_upper,
                "valuation_basis":"canonical receipt-block oracle estimate; exact token and native units"}
            # Recheck after fee/oracle reads so a reorg during accounting cannot settle holds.
            final = await rpc.call("eth_getBlockByNumber",[found["blockNumber"],False])
            if not final or final["hash"].lower() != found["blockHash"].lower():
                raise ValueError("receipt changed during accounting")
            status = ("cancelled" if cancelled else "confirmed" if success else "reverted") if finalized else "provisional"
            with journal.store.atomic():
                journal.update(id,status,receipt=json.dumps(found),pnl=json.dumps(pnl))
                if finalized:
                    # Do not let a lower settlement valuation restore a previously spent gas budget.
                    submission = json.loads(row["metadata"])["economics"]["valuation"]
                    reserve_price = max(bounds["native_usd_upper"],Decimal(submission["native_usd_upper"]))
                    budget_cost = Decimal(native_cost)*reserve_price/10**18
                    journal.store.settle("own:"+id,budget_cost,journal.day(timestamp))
                    if native_cost > int(row["gas_native"]) or budget_cost > Decimal(row["gas_usd"]):
                        journal.stop("actual_cost_exceeded_reservation")
            outcomes.append({"intent_id":id,"status":status,"pnl":pnl})
        except Exception as error:
            # Never release capital on undecodable or incompletely valued receipts.
            journal.stop("own_accounting_verification_failed")
            journal.update(id,"accounting_blocked")
            outcomes.append({"intent_id":id,"status":"accounting_blocked","reason":type(error).__name__})
    return outcomes
