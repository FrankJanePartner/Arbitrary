import runpy

import pytest


@pytest.mark.asyncio
async def test_fork_proxy_blocks_broadcasts_and_stops_at_budget():
    scope = runpy.run_path("scripts/bounded-fork.py")

    class RPC:
        calls = 0
        async def call(self, method, params):
            self.calls += 1
            return "0x1"

    rpc = RPC()
    budget = scope["ReadBudget"](rpc, 1)
    with pytest.raises(ValueError, match="non_read_method_blocked"):
        await budget.call("eth_sendRawTransaction", ["0xdead"])
    assert rpc.calls == 0
    assert await budget.call("eth_chainId", []) == "0x1"
    with pytest.raises(ValueError, match="fork_request_budget_exhausted"):
        await budget.call("eth_getCode", [])
    assert rpc.calls == 1
