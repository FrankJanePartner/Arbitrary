"""Unsigned bounded research. No signer, state overrides or execution submission."""
import time
from decimal import Decimal

from web3 import Web3

from ..market.prices import prices, price_diagnostics, validate_price_point
from ..market.quotes import QuoteService
from ..market.rpc import RpcQuotaExceeded, RpcRateLimited, validate_head
from ..models import FeeEstimate
from .economics import evaluate_own_capital, validate_lab_policy
from .graph import bounded_cycles, refinement_sizes, research_sizes
from .market import pool_tasks, verify_pool, verify_tokens, verify_venue


def safe_reason(error):
    # External provider messages can contain credentials; never persist them.
    known = {"stale chain head": "stale_chain_head",
             "sequencer unavailable or recovery grace period": "sequencer_unavailable_or_grace_period",
             "missing sequencer feed": "missing_sequencer_feed",
             "missing verified price feed": "missing_verified_price_feed",
             "missing verified quoter": "missing_verified_quoter", "zero quote": "zero_quote",
             "laboratory_policy_safeguards_weakened": "laboratory_policy_safeguards_weakened"}
    if type(error) is ValueError and str(error) in known:
        return known[str(error)]
    if type(error) is ValueError and str(error) in {
        "token_decimals_mismatch", "token_has_no_code", "venue_has_no_code",
        "venue_factory_mismatch", "pool_tokens_mismatch", "pool_factory_mismatch",
        "pool_has_no_code", "pool_fee_mismatch"}:
        return str(error)
    return type(error).__name__


def economics_prefilter(quote, conversion, policy, now, merchant_fee_bps):
    """Optimistic rejection bound: one wei gas cannot certify execution economics."""
    fees = FeeEstimate(gas_limit=1, max_fee_per_gas=1, priority_fee=0,
                       max_native_cost=1, expected_native_cost=1, components={})
    decision = evaluate_own_capital(quote, fees, conversion, policy, now, merchant_fee_bps)
    return {"net_usd_upper_bound_before_real_gas": str(decision.expected_net_usd),
            "costs": decision.model_dump(mode="json"),
            "real_gas_estimated": False,
            "promising": decision.eligible,
            "reasons": decision.reasons + ([] if decision.eligible else ["fails_optimistic_cost_bound"])}


async def discover(chain, policy, rpc, *, sizes=None, pool_checks=24, route_limit=24,
                   offset=0, batch=False, refine=2, min_reserve="0.001"):
    if not 1 <= pool_checks <= 256 or not 1 <= route_limit <= 256 or offset < 0:
        raise ValueError("invalid discovery bounds")
    validate_lab_policy(policy)
    amounts = research_sizes(sizes) if sizes is not None else research_sizes()
    report = {"chain_id": chain.chain_id, "network": chain.name, "broadcast": False,
              "live_ready": False, "realized_profitable": False,
              "status": "BLOCKED", "pools": [], "pool_outcomes": [], "routes": [],
              "snapshot_valid": False, "funding_approved": False,
              "execution_blocker": "own_capital_deployment_manifest_required_for_simulation",
              "research_amounts_raw": [str(a) for a in amounts]}
    start_units = rpc.usage_snapshot()["request_units"]
    rpc.max_attempts = 1
    try:
        await rpc.check_chain(force=True)
        head = await rpc.head(chain.max_head_age)
        block = int(head["number"], 16)
        timestamp = int(head["timestamp"], 16)
        report.update(block=block, block_hash=head["hash"], block_timestamp=timestamp)
        await verify_tokens(chain, rpc, block, batch)
        token = next(t for t in chain.tokens if t.loan and t.symbol == "USDC")
        if token.decimals != 6:
            raise ValueError("research requires six-decimal USDC")
        conversion = None
        try:
            conversion = await prices(chain, rpc, token, block, timestamp, policy.price_max_age)
            report["oracle"] = price_diagnostics(conversion, timestamp, policy.price_max_age)
        except (RpcQuotaExceeded, RpcRateLimited):
            raise
        except Exception as error:
            report["oracle_blocker"] = safe_reason(error)
            if hasattr(error, "details"):
                report["oracle_details"] = error.details
        verified, failed, pools = set(), set(), []
        tasks = pool_tasks(chain)
        # A rotating window covers the reviewed universe across bounded observations.
        selected = (tasks + tasks)[offset % len(tasks):offset % len(tasks) + min(pool_checks, len(tasks))]
        report.update(pool_tasks_total=len(tasks), pool_task_offset=offset,
                      next_pool_offset=(offset + len(selected)) % len(tasks))
        for venue, a, b, fee in selected:
            # Reserve a quote/evidence budget instead of spending it all on factories.
            if rpc.session_call_limit is not None and (
                rpc.usage_snapshot()["request_units"] - start_units + 20
                > (rpc.session_call_limit - start_units) * 0.6
            ):
                report["discovery_stop"] = "reserved_quote_budget"
                break
            row = {"venue": venue.name, "token0": a.symbol, "token1": b.symbol, "fee": fee}
            report["pool_outcomes"].append(row)
            if venue.router in failed:
                row.update(outcome="REJECTED", reason="venue_verification_failed")
                continue
            try:
                if venue.router not in verified:
                    await verify_venue(venue, rpc, block)
                    verified.add(venue.router)
                pool, reason = await verify_pool(venue, a, b, fee, rpc, block, min_reserve, batch)
                row.update(outcome="ACCEPTED" if pool else "FILTERED", reason=reason)
                if pool:
                    pools.append(pool)
                    report["pools"].append(pool.model_dump(mode="json"))
            except (RpcQuotaExceeded, RpcRateLimited) as error:
                row.update(outcome="BUDGET_STOP", reason=safe_reason(error))
                raise
            except Exception as error:
                row.update(outcome="REJECTED", reason=safe_reason(error))
                # A failing pool does not blacklist other pools from a verified venue.
                if venue.router not in verified:
                    failed.add(venue.router)
        routes, graph = bounded_cycles(pools, token.address, chain.chain_id)
        report.update(graph=graph, routes_found=len(routes), pools_found=len(pools))
        quotes = QuoteService(chain, rpc)
        for route in routes[:route_limit]:
            row = {"route_id": Web3.keccak(text=route.model_dump_json()).hex(),
                   "route": route.model_dump(mode="json"), "samples": []}
            report["routes"].append(row)
            observed, scores = [], {}

            async def sample(amount, adaptive=False):
                evidence = {"amount_in_raw": str(amount), "adaptive": adaptive,
                            "quote_positive": False, "simulation_positive": False,
                            "economically_eligible": False, "live_ready": False,
                            "executor_simulated": False, "realized_profitable": False}
                row["samples"].append(evidence)
                try:
                    quote = await quotes.quote_route(route, amount, block, detailed=False)
                    observed.append((amount, quote.amount_out))
                    evidence.update(amount_out_raw=str(quote.amount_out),
                        surplus_token=str(Decimal(quote.amount_out - amount) / 10**token.decimals),
                        quote_positive=quote.amount_out > amount, outcome="QUOTED")
                    if conversion:
                        evidence.update(economics_prefilter(quote, conversion, policy,
                                                           timestamp, chain.merchant_fee_bps))
                        scores[amount] = Decimal(evidence["net_usd_upper_bound_before_real_gas"])
                    else:
                        evidence.update(promising=False, reasons=["oracle_unavailable"])
                    if evidence["promising"]:
                        detailed = await quotes.quote_route(route, amount, block, detailed=True)
                        if detailed.amount_out != quote.amount_out:
                            evidence.update(promising=False, reasons=["detailed_quote_mismatch"])
                        else:
                            evidence["hop_outputs"] = [str(v) for v in detailed.hop_outputs]
                            evidence["reasons"] = ["requires_fresh_executeOwn_validation"]
                except (RpcQuotaExceeded, RpcRateLimited) as error:
                    evidence.update(outcome="BUDGET_STOP", reasons=[safe_reason(error)])
                    raise
                except Exception as error:
                    evidence.update(outcome="REJECTED", reasons=[safe_reason(error)])

            for amount in amounts:
                await sample(amount)
            for amount in refinement_sizes(observed, max(amounts), refine, scores):
                await sample(amount, True)
        report["segment_cache_hits"] = quotes.segment_cache_hits
        final = await rpc.call("eth_getBlockByNumber", [hex(block), False])
        report["snapshot_valid"] = bool(final and final["hash"] == head["hash"])
        now = int(time.time())
        validate_head(head, chain.max_head_age, now)
        if conversion:
            validate_price_point(conversion, now, policy.price_max_age)
        report["status"] = "COMPLETED" if report["snapshot_valid"] else "BLOCK_CHANGED"
    except Exception as error:
        report.update(status="PARTIAL" if report["pool_outcomes"] else "BLOCKED",
                      reason=safe_reason(error), snapshot_valid=False)
    finally:
        if report.get("pool_tasks_total"):
            report["next_pool_offset"] = (offset + len(report["pool_outcomes"])) % report["pool_tasks_total"]
        report["rpc_usage"] = rpc.usage_snapshot()
        samples = [s for r in report["routes"] for s in r["samples"]]
        report["summary"] = {"samples": len(samples),
            "quote_positive": sum(s["quote_positive"] for s in samples),
            "promising": sum(bool(s.get("promising")) for s in samples),
            "simulation_positive": 0, "economically_eligible": 0, "live_ready": 0,
            "realized_profitable": 0}
    return report
