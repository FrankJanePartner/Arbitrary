from pathlib import Path
import pytest
from flasharb.config import load_config
from flasharb.market.prices import prices, read_price


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,started", [(1, 1), (0, 0), (0, 9900)])
async def test_sequencer_outage_or_grace_blocks_prices(answer, started):
    chain = next(c for c in load_config(Path("config/app.yaml")).chains if c.chain_id == 42161)

    class RPC:
        async def contract_call(self, to, sig, *args):
            if to == chain.sequencer_feed:
                return (1, answer, started, started, 1)
            if sig == "decimals()":
                return (8,)
            return (1, 100000000, 9900, 9900, 1)

    with pytest.raises(ValueError, match="sequencer"):
        await prices(chain, RPC(), chain.tokens[0], 1, 10000, 300)


@pytest.mark.asyncio
@pytest.mark.parametrize("updated,valid,reason", [
    (9700, True, None), (9699, False, "stale"),
    (10001, False, "future_timestamp"), (0, False, "missing_timestamp"),
])
async def test_global_fallback_round_boundary_and_diagnostics(updated, valid, reason):
    from flasharb.market.prices import OracleRoundError
    token = load_config(Path("config/app.yaml")).chains[0].tokens[0].model_copy(
        update={"oracle_policy": None}
    )

    class RPC:
        async def contract_call(self, to, signature, *args):
            return (8,) if signature == "decimals()" else (3, 100000000, updated, updated, 3)

    if valid:
        assert await read_price(RPC(), token, 1, 10000, 300) == (1, updated)
    else:
        with pytest.raises(OracleRoundError) as error:
            await read_price(RPC(), token, 1, 10000, 300)
        assert reason in error.value.details["reasons"]
        assert error.value.details["token"] == token.symbol
        assert error.value.details["max_age_seconds"] == 300
