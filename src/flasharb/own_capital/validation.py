"""Read-only validation of a real, explicitly identified own-capital deployment."""
import json
import time
from decimal import Decimal
from pathlib import Path

from eth_abi import encode
from pydantic import Field
from web3 import Web3

from ..execution.fees import estimate_fees
from ..market.prices import prices, price_bounds, price_diagnostics, validate_price_point
from ..market.quotes import QuoteService
from ..market.rpc import validate_head
from ..models import Model, Route
from .discovery import safe_reason
from .economics import evaluate_own_capital, validate_lab_policy
from .market import ZERO, verify_pool, verify_tokens, verify_venue


class ValidationFailure(ValueError):
    pass


class Deployment(Model):
    chain_id: int
    executor: str
    codehash: str
    funder: str
    operator: str
    merchant: str
    merchant_fee_bps: int = Field(ge=0, le=1000)
    approved_principal_raw: int = Field(default=0, ge=0)


def artifact_matches(code, artifact):
    """Compare all executable bytes, masking only compiler-declared immutables."""
    deployed = artifact["deployedBytecode"]
    expected = bytearray.fromhex(deployed["object"].removeprefix("0x"))
    actual = bytearray.fromhex(code.removeprefix("0x"))
    if not expected or len(expected) != len(actual):
        return False
    for references in deployed.get("immutableReferences", {}).values():
        for ref in references:
            start, length = ref["start"], ref["length"]
            if start < 0 or length != 32 or start + length > len(expected):
                return False
            expected[start:start + length] = actual[start:start + length] = bytes(length)
    return actual == expected


def execution_tx(deployment, route, amount, outputs, minimum, deadline, intent):
    hops = [hop.model_copy(update={"min_out": max(1, out)})
            for hop, out in zip(route.hops, outputs, strict=True)]
    signature = "executeOwn(bytes32,address,uint256,(uint8,address,address,address,uint24,uint256)[],uint256,uint256)"
    data = Web3.keccak(text=signature)[:4] + encode(
        ["bytes32", "address", "uint256", "(uint8,address,address,address,uint24,uint256)[]", "uint256", "uint256"],
        [intent, route.hops[0].token_in, amount, [h.abi_tuple() for h in hops], minimum, deadline])
    return {"from": Web3.to_checksum_address(deployment.operator),
            "to": Web3.to_checksum_address(deployment.executor), "data": "0x" + data.hex()}


def funding_gate(validation, deployment=None):
    # No own-capital signer/journal integration is approved by this laboratory.
    blockers = ["independent_security_review_and_production_release_required",
        "dedicated_wallet_token_behavior_and_fee_cap_attestations_required",
        "two_party_one_trade_authorization_required",
        "own_capital_signing_disabled_by_default",
        "reconciled_journal_and_final_pre_signing_validation_required"]
    if not validation.get("economically_eligible") or not validation.get("snapshot_valid"):
        blockers.append("fresh_economically_eligible_validation_required")
    if deployment is None or deployment.approved_principal_raw <= 0:
        blockers.append("no_approved_principal")
    if validation.get("fee_model") == "op":
        blockers.append("op_l1_operator_fee_hard_cap_unproven")
    return {"live_ready": False, "funding_allowed": False, "blockers": blockers}


async def validate_candidate(chain, policy, rpc, candidate, deployment, artifact=None, intent_id=None):
    result = {"chain_id": chain.chain_id, "broadcast": False, "status": "BLOCKED",
              "quote_positive": False, "simulation_positive": False,
              "economically_eligible": False, "live_ready": False,
              "realized_profitable": False, "snapshot_valid": False,
              "fee_model": chain.fee_model, "reasons": []}
    try:
        validate_lab_policy(policy)
        if deployment.chain_id != chain.chain_id:
            raise ValidationFailure("deployment_chain_mismatch")
        route = Route.model_validate(candidate["route"])
        amount = int(candidate["amount_in_raw"])
        if route.chain_id != chain.chain_id or amount <= 0:
            raise ValidationFailure("candidate_chain_or_amount_mismatch")
        await rpc.check_chain(force=True)
        head = await rpc.head(chain.max_head_age)
        block, timestamp = int(head["number"], 16), int(head["timestamp"], 16)
        result.update(block=block, block_hash=head["hash"], block_timestamp=timestamp)
        tokens = {t.address.lower(): t for t in chain.tokens}
        if any(h.token_in.lower() not in tokens or h.token_out.lower() not in tokens
               for h in route.hops):
            raise ValidationFailure("route_outside_reviewed_token_catalog")
        loan = tokens[route.hops[0].token_in.lower()]
        if not loan.loan or loan.symbol != "USDC" or loan.decimals != 6 or amount > 500 * 10**6:
            raise ValidationFailure("unreviewed_asset_or_research_cap_exceeded")
        await verify_tokens(chain, rpc, block)
        venues = {v.router.lower(): v for v in chain.venues}
        checked = set()
        for hop in route.hops:
            if hop.router.lower() not in venues:
                raise ValidationFailure("route_outside_reviewed_venue_catalog")
            venue = venues[hop.router.lower()]
            if hop.kind != venue.kind or (hop.kind and hop.fee not in venue.fee_tiers):
                raise ValidationFailure("adapter_or_fee_mismatch")
            if hop.router.lower() not in checked:
                await verify_venue(venue, rpc, block)
                checked.add(hop.router.lower())
            pool, _ = await verify_pool(venue, tokens[hop.token_in.lower()],
                tokens[hop.token_out.lower()], hop.fee, rpc, block)
            if pool is None or pool.address.lower() != hop.pool.lower():
                raise ValidationFailure("route_pool_identity_or_liquidity_failed")
        code = await rpc.call("eth_getCode", [deployment.executor, hex(block)])
        if Web3.keccak(hexstr=code).hex().removeprefix("0x").lower() != deployment.codehash.removeprefix("0x").lower():
            raise ValidationFailure("executor_codehash_mismatch")
        artifact = artifact or json.loads(Path("contracts/out/OwnCapitalExecutor.sol/OwnCapitalExecutor.json").read_text())
        if not artifact_matches(code, artifact):
            raise ValidationFailure("executor_artifact_mismatch")

        async def read(to, signature, inputs=None, args=None, outputs=None):
            return (await rpc.contract_call(to, signature, inputs or [], args or [],
                                            outputs or ["address"], block))[0]

        for signature, expected in (("funder()", deployment.funder), ("owner()", deployment.funder),
                                    ("operator()", deployment.operator), ("merchant()", deployment.merchant),
                                    ("pendingOwner()", ZERO)):
            if (await read(deployment.executor, signature)).lower() != expected.lower():
                raise ValidationFailure("executor_role_mismatch")
        if await read(deployment.executor, "paused()", outputs=["bool"]):
            raise ValidationFailure("executor_paused")
        bps = await read(deployment.executor, "merchantFeeBps()", outputs=["uint16"])
        if bps != deployment.merchant_fee_bps:
            raise ValidationFailure("merchant_fee_mismatch")
        for address in {h.token_in for h in route.hops}:
            if not await read(deployment.executor, "tokens(address)", ["address"], [address], ["bool"]):
                raise ValidationFailure("token_not_allowed_by_executor")
        cap = await read(deployment.executor, "maxTradeAmount(address)", ["address"], [loan.address], ["uint256"])
        if amount > cap:
            raise ValidationFailure("executor_cap_exceeded")
        for hop in route.hops:
            kind = await read(deployment.executor, "routerKind(address)", ["address"], [hop.router], ["uint8"])
            if kind != hop.kind + 1:
                raise ValidationFailure("router_not_allowed_by_executor")
        balance = await read(loan.address, "balanceOf(address)", ["address"], [deployment.funder], ["uint256"])
        allowance = await read(loan.address, "allowance(address,address)", ["address", "address"],
                               [deployment.funder, deployment.executor], ["uint256"])
        result["capital"] = {"required_raw": str(amount), "balance_raw": str(balance),
                             "allowance_raw": str(allowance), "approved_raw": str(deployment.approved_principal_raw)}
        if balance < amount or allowance < amount:
            raise ValidationFailure("insufficient_actual_balance_or_allowance")
        conversion = await prices(chain, rpc, loan, block, timestamp, policy.price_max_age)
        result["oracle"] = price_diagnostics(conversion, timestamp, policy.price_max_age)
        quotes = QuoteService(chain, rpc)
        search = await quotes.quote_route(route, amount, block, detailed=False)
        quote = await quotes.quote_route(route, amount, block, detailed=True)
        result.update(quote_positive=quote.amount_out > amount, amount_in_raw=str(amount),
                      amount_out_raw=str(quote.amount_out), quote=quote.model_dump(mode="json"))
        if quote.amount_out != search.amount_out:
            raise ValidationFailure("detailed_quote_mismatch")
        # Compound per-hop bounds: later minimums also allow earlier hop slippage.
        outputs = [out * (10000 - policy.slippage_bps)**(i + 1) // 10000**(i + 1)
                   for i, out in enumerate(quote.hop_outputs)]
        deadline = timestamp + policy.deadline_seconds
        intent = (Web3.to_bytes(hexstr=intent_id) if intent_id else
                  Web3.keccak(text=f"own-lab:{chain.chain_id}:{head['hash']}:{route.model_dump_json()}:{amount}:{deployment.executor}"))
        if len(intent) != 32 or not any(intent):
            raise ValidationFailure("invalid_intent_id")
        if await read(deployment.executor, "usedIntents(bytes32)", ["bytes32"], [intent], ["bool"]):
            raise ValidationFailure("intent_already_used")
        history = await rpc.call("eth_feeHistory", ["0x1", hex(block), [50]])
        if int(history["oldestBlock"], 16) != block or len(history["reward"]) != 1:
            raise ValidationFailure("fee_snapshot_mismatch")
        tip = int(history["reward"][0][0], 16)
        base = int(head["baseFeePerGas"], 16)
        fee_snapshot = {"price": max(1, base + tip), "tip": tip}
        minimum = 1
        for _ in range(3):
            tx = execution_tx(deployment, route, amount, outputs, minimum, deadline, intent)
            await rpc.call("eth_call", [tx, hex(block)])
            result["simulation_positive"] = True
            fees = await estimate_fees(tx, chain, rpc, block, fee_snapshot)
            decision = evaluate_own_capital(quote, fees, conversion, policy, timestamp, bps)
            result.update(fees=fees.model_dump(mode="json"), economics=decision.model_dump(mode="json"))
            if not decision.eligible:
                result["reasons"] = decision.reasons
                break
            if minimum >= decision.min_profit_token:
                result["economically_eligible"] = True
                break
            minimum = decision.min_profit_token
        else:
            result["reasons"].append("minimum_profit_gas_estimate_not_converged")
        # Both wall-clock freshness and canonicality are necessary after all RPC work.
        now = int(time.time())
        validate_head(head, chain.max_head_age, now)
        validate_price_point(conversion, now, policy.price_max_age)
        if now >= deadline:
            raise ValidationFailure("execution_deadline_expired")
        canonical = await rpc.call("eth_getBlockByNumber", [hex(block), False])
        result["snapshot_valid"] = bool(canonical and canonical["hash"] == head["hash"])
        if not result["snapshot_valid"]:
            raise ValidationFailure("canonical_block_changed")
        native = int(await rpc.call("eth_getBalance", [deployment.operator, hex(block)]), 16)
        if native < fees.max_native_cost:
            raise ValidationFailure("operator_gas_balance_insufficient")
        remaining_usd = (Decimal(native - fees.max_native_cost)
                         * price_bounds(conversion)["native_usd_lower"] / 10**18)
        if remaining_usd < policy.low_balance_usd:
            raise ValidationFailure("operator_native_reserve_insufficient")
        # The final reads can be slow. No awaited operation may follow these checks.
        now = int(time.time())
        validate_head(head, chain.max_head_age, now)
        validate_price_point(conversion, now, policy.price_max_age)
        if now >= deadline:
            raise ValidationFailure("execution_deadline_expired")
        result["status"] = "VALIDATED" if result["economically_eligible"] else "REJECTED"
        if result["economically_eligible"]:
            result["execution"] = {"transaction":tx,"intent_id":"0x"+intent.hex(),
                "deadline":deadline,"customer_minimum_raw":str(minimum),
                "prices":conversion.model_dump(mode="json")}
    except Exception as error:
        result["economically_eligible"] = False
        result["snapshot_valid"] = False
        # Our own validation reasons contain no provider content.
        reason = str(error) if isinstance(error, ValidationFailure) else safe_reason(error)
        result["reasons"].append(reason)
        if hasattr(error, "details"):
            result["oracle_details"] = error.details
    finally:
        result["funding_gate"] = funding_gate(result, deployment)
        result["rpc_usage"] = rpc.usage_snapshot()
    return result
