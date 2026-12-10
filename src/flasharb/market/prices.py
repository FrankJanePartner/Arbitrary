from decimal import Decimal
from ..models import PricePoint


class OracleRoundError(ValueError):
    def __init__(self, details):
        super().__init__("stale or invalid oracle round")
        self.details = details


async def read_price(rpc, token, block, now, max_age):
    if not token.oracle:
        raise ValueError("missing verified price feed")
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
    if reasons:
        raise OracleRoundError({
            "token": token.symbol, "feed": token.oracle, "block": block,
            "round_id": str(rd[0]), "answer": str(rd[1]), "started_at": rd[2],
            "updated_at": rd[3], "answered_in_round": str(rd[4]), "decimals": decimals,
            "reference_timestamp": now, "age_seconds": now - rd[3],
            "max_age_seconds": max_age, "reasons": reasons,
        })
    if decimals > 36:
        raise ValueError("invalid price decimals")
    return Decimal(rd[1]) / 10**decimals, rd[3]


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
            or now - round_data[2] <= config.sequencer_grace_seconds
        ):
            raise ValueError("sequencer unavailable or recovery grace period")
    native = next(t for t in config.tokens if t.address.lower() == config.native_token.lower())
    np, nt = await read_price(rpc, native, block, now, max_age)
    lp, lt = await read_price(rpc, loan, block, now, max_age)
    return PricePoint(
        native_usd=np, loan_usd=lp, updated_at=min(nt, lt), loan_decimals=loan.decimals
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
