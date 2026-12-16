from decimal import Decimal

import pytest

from flasharb.models import FeeEstimate, Policy, PricePoint, Quote
from flasharb.own_capital.economics import available_sizes, evaluate_own_capital
from test_market import route


def test_sizes_reserve_pending_principal_and_never_exceed_cap():
    assert available_sizes(29_000_000, 4_000_000, 10_000_000, 1_000_000) == [
        1_000_000, 3_162_277, 10_000_000]
    assert available_sizes(29, 25, 10, 5) == []
    assert available_sizes(10, 0, 10, 10) == [10]
    assert available_sizes(10, 12, 10, 1) == []


@pytest.mark.parametrize('args', [(-1,0,10,1), (1,-1,10,1), (1,0,0,1),
                                 (1,0,10,0), (1.5,0,10,1), (True,0,10,1)])
def test_invalid_capital_limits_rejected(args):
    with pytest.raises(ValueError):
        available_sizes(*args)


def evaluate(output, min_profit='0.001', **overrides):
    q = Quote(route=route(), block_number=10, amount_in=1_000_000,
              amount_out=output, hop_outputs=[1_000_000, output])
    fees = FeeEstimate(gas_limit=1, max_fee_per_gas=10**15, priority_fee=0,
                       max_native_cost=10**15, expected_native_cost=10**15, components={})
    price = PricePoint(native_usd=1, loan_usd=1, updated_at=100, loan_decimals=6)
    p = Policy(min_profit_usd=Decimal(min_profit), safety_buffer_usd=0,
               slippage_bps=0, **overrides)
    return evaluate_own_capital(q, fees, price, p, now=101)


def test_small_profit_requires_gas_and_strict_positive_net():
    positive = evaluate(1_002_000)
    assert positive.eligible and positive.expected_net_usd == Decimal('0.001')
    assert positive.flash_loan_fee_usd == 0
    assert positive.min_profit_token == 2000
    assert not evaluate(1_001_000, min_profit='0').eligible  # exactly zero after gas
    assert not evaluate(1_000_500, min_profit='0').eligible


def test_native_gas_limit_still_enforced_with_own_funds():
    d = evaluate(1_010_000, max_tx_usd=Decimal('0.0005'))
    assert not d.eligible and 'transaction_budget' in d.reasons
