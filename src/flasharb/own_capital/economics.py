from math import isqrt
from decimal import Decimal

from ..strategy.economics import evaluate_profit


def validate_lab_policy(policy):
    if (policy.min_profit_usd < Decimal("0.25")
            or policy.safety_buffer_usd < Decimal("0.10")
            or policy.max_tx_usd > Decimal("0.10")
            or policy.daily_usd > Decimal("1")
            or policy.global_daily_usd > Decimal("1")):
        raise ValueError("laboratory_policy_safeguards_weakened")


def available_sizes(balance, reserved, max_trade, min_trade):
    """Three bounded raw-token sizes; reserve in-flight funds before calling."""
    if any(type(n) is not int for n in (balance, reserved, max_trade, min_trade)):
        raise ValueError("raw token amounts must be integers")
    if min(balance, reserved) < 0 or max_trade <= 0 or min_trade <= 0:
        raise ValueError("invalid capital limits")
    high = min(max(0, balance - reserved), max_trade)
    if high < min_trade:
        return []
    return sorted({min_trade, isqrt(min_trade * high), high})


def evaluate_own_capital(quote, fees, conversion, policy, now, merchant_fee_bps=0):
    """Apply the same cost guards with zero borrowing fee; require positive net.

    Fees must describe executeOwn, not a flash-loan executor. This helper does not
    verify an executable route, an allowance, a balance or the fee estimate itself.
    """
    decision = evaluate_profit(quote, 0, fees, conversion, policy, now, merchant_fee_bps)
    if decision.expected_net_usd <= 0 and "insufficient_profit" not in decision.reasons:
        decision.reasons.append("insufficient_profit")
        decision.eligible = False
    # The self-funded contract requires at least one smallest token unit of profit.
    decision.min_profit_token = max(1, decision.min_profit_token)
    return decision
