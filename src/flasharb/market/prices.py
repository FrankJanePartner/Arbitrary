from decimal import Decimal
from ..models import PricePoint, FeedObservation


class OracleRoundError(ValueError):
    def __init__(self, details):
        super().__init__("stale or invalid oracle round")
        self.details = details


async def read_feed(rpc, token, block, now, max_age):
    if not token.oracle:
        raise ValueError("missing verified price feed")
    policy = token.oracle_policy
    if policy and policy.proxy.lower() != token.oracle.lower():
        raise ValueError("oracle policy proxy mismatch")
    max_age = policy.max_age_seconds if policy else max_age
    limit_source = "reviewed_feed_policy" if policy else "global_fallback"
    rd = await rpc.contract_call(
        token.oracle,
        "latestRoundData()",
        [],
        [],
        ["uint80", "int256", "uint256", "uint256", "uint80"],
        block,
    )
    decimals = (await rpc.contract_call(token.oracle, "decimals()", [], [], ["uint8"], block))[0]
    reasons = []
    if rd[1] <= 0:
        reasons.append("nonpositive_answer")
    if rd[3] == 0:
        reasons.append("missing_timestamp")
    elif rd[3] > now:
        reasons.append("future_timestamp")
    elif now - rd[3] > max_age:
        reasons.append("stale")
    if rd[4] < rd[0]:
        reasons.append("incomplete_round")
    if decimals > 36 or (policy and decimals != policy.expected_decimals):
        reasons.append("decimals_mismatch")
    if reasons:
        raise OracleRoundError({
            "token": token.symbol, "feed": token.oracle, "block": block,
            "round_id": str(rd[0]), "answer": str(rd[1]), "started_at": rd[2],
            "updated_at": rd[3], "answered_in_round": str(rd[4]), "decimals": decimals,
            "reference_timestamp": now, "age_seconds": now - rd[3],
            "max_age_seconds": max_age, "reasons": reasons,
            "limit_source": limit_source,
        })
    observation = FeedObservation(
        token=token.symbol, feed=token.oracle, updated_at=rd[3], max_age_seconds=max_age,
        uncertainty_bps=policy.uncertainty_bps if policy else 0, round_id=str(rd[0]),
        answered_in_round=str(rd[4]), decimals=decimals, limit_source=limit_source,
    )
    return Decimal(rd[1]) / 10**decimals, observation


async def read_price(rpc, token, block, now, max_age):
    value, observation = await read_feed(rpc, token, block, now, max_age)
    return value, observation.updated_at


def validate_price_point(point, now, fallback_max_age):
    """One validity predicate for cache reuse, economics, final simulation and signing."""
    if (point.native_feed is None) != (point.loan_feed is None):
        raise ValueError("incomplete oracle observations")
    observations = [("native", point.native_feed), ("loan", point.loan_feed)]
    if point.native_feed is None:
        # Legacy/test snapshots without reviewed feed data retain the strict fallback.
        observations = [("combined", FeedObservation(
            token="legacy", feed="unavailable", updated_at=point.updated_at,
            max_age_seconds=fallback_max_age, round_id="0", answered_in_round="0",
            decimals=0, limit_source="global_fallback"))]
    for role, observation in observations:
        age = now - observation.updated_at
        reasons = (["missing_timestamp"] if observation.updated_at <= 0 else
                   ["future_timestamp"] if age < 0 else
                   ["stale"] if age > observation.max_age_seconds else [])
        if reasons:
            raise OracleRoundError(observation.model_dump() | {
                "role": role, "reference_timestamp": now, "age_seconds": age, "reasons": reasons,
            })


def price_is_fresh(point, now, fallback_max_age):
    try:
        validate_price_point(point, now, fallback_max_age)
        return True
    except ValueError:
        return False


def price_expiry(point, fallback_max_age):
    if point.native_feed is None or point.loan_feed is None:
        return point.updated_at + fallback_max_age
    return min(f.updated_at + f.max_age_seconds for f in (point.native_feed, point.loan_feed))


def price_bounds(point):
    native = Decimal(point.native_feed.uncertainty_bps if point.native_feed else 0) / 10000
    loan = Decimal(point.loan_feed.uncertainty_bps if point.loan_feed else 0) / 10000
    return {
        "native_usd_lower": point.native_usd * (1 - native),
        "native_usd_upper": point.native_usd * (1 + native),
        "loan_usd_lower": point.loan_usd * (1 - loan),
        "loan_usd_upper": point.loan_usd * (1 + loan),
    }


def price_diagnostics(point, now, fallback_max_age):
    return {
        "feeds": {role: feed.model_dump() | {
            "age_seconds": now - feed.updated_at,
            "valid_until": feed.updated_at + feed.max_age_seconds,
        } for role, feed in (("native", point.native_feed), ("loan", point.loan_feed)) if feed},
        "valid_until": price_expiry(point, fallback_max_age),
        "valuation": {key: str(value) for key, value in price_bounds(point).items()},
        "warning": "Configured uncertainty allowances are not guaranteed market-price bounds",
    }


async def prices(config, rpc, loan, block, now, max_age):
    if config.chain_id in (42161, 8453, 10) and not config.sequencer_feed:
        raise ValueError("missing sequencer feed")
    if config.sequencer_feed:
        round_data = await rpc.contract_call(
            config.sequencer_feed,
            "latestRoundData()",
            [],
            [],
            ["uint80", "int256", "uint256", "uint256", "uint80"],
            block,
        )
        if (
            round_data[1] != 0
            or round_data[2] == 0
            or round_data[2] > now
            or round_data[3] == 0
            or round_data[3] > now
            or round_data[4] < round_data[0]
            or now - round_data[2] <= config.sequencer_grace_seconds
        ):
            raise ValueError("sequencer unavailable or recovery grace period")
    native = next(t for t in config.tokens if t.address.lower() == config.native_token.lower())
    for token in (native, loan):
        if token.oracle_policy and token.oracle_policy.chain_id != config.chain_id:
            raise ValueError("oracle policy chain mismatch")
    np, native_feed = await read_feed(rpc, native, block, now, max_age)
    lp, loan_feed = await read_feed(rpc, loan, block, now, max_age)
    return PricePoint(
        native_usd=np, loan_usd=lp, updated_at=min(native_feed.updated_at, loan_feed.updated_at),
        loan_decimals=loan.decimals, native_feed=native_feed, loan_feed=loan_feed,
    )


async def loan_terms(config, rpc, asset, block):
    premium = (
        await rpc.contract_call(
            config.pool, "FLASHLOAN_PREMIUM_TOTAL()", [], [], ["uint128"], block
        )
    )[0]
    configuration = (
        await rpc.contract_call(
            config.pool, "getConfiguration(address)", ["address"], [asset], ["uint256"], block
        )
    )[0]
    if not (configuration >> 56) & 1 or (configuration >> 60) & 1 or not (configuration >> 63) & 1:
        raise ValueError("reserve inactive, paused or flash loans disabled")
    # Aave V3 reserve tuple: aToken is the ninth ABI word, including packed configuration.
    result = await rpc.contract_call(
        config.pool,
        "getReserveData(address)",
        ["address"],
        [asset],
        [
            "(uint256,uint128,uint128,uint128,uint128,uint128,uint40,uint16,address,address,address,address,uint128,uint128,uint128)"
        ],
        block,
    )
    atoken = result[0][8]
    liquidity = (
        await rpc.contract_call(
            asset, "balanceOf(address)", ["address"], [atoken], ["uint256"], block
        )
    )[0]
    return premium, liquidity
