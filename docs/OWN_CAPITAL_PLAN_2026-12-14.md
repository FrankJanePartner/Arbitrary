# Own-capital arbitrage plan and quote investigation

## What is established

The supplied December 11 live logs show real quotes and rejected round trips on
Ethereum, Polygon and Avalanche, not a profitable executed trade. Oracle checks
passed in that window after the feed-policy update. Some quoted outputs lose most
of the starting amount. We have not independently replayed those pools against the
historical chain to distinguish illiquidity from quote or integration defects.
Passing unit tests alone cannot resolve that question. Current VPS liveness and
balances have not been checked in this development session.

The code scans configured Uniswap V2/V3 venues, quotes closed two/three-hop routes,
samples sizes, refreshes candidates, simulates an Aave-funded executor, evaluates
costs and submits only eligible live intents. Both directions exist in cycle
construction; increasing the route count alone does not establish an advantage.
Route windows rotate in memory, but reset on process restart. Default sizes sample
only the endpoints ($100 and $10,000 in six-decimal loan units). An attractive
intermediate size can be missed. Loan sizes are raw token units, not universal USD.
Do not change size policy globally without checking each loan token's decimals.

## Work prepared today

- Keep each successful sampled size in its route observation, including decimal
  token amounts, round-trip return in basis points, rounded borrowing premium and
  separate own-capital/flash-loan surplus before other costs. Partial evidence
  survives a later sample failure through the existing observation finally block.
- Add readable starting-token amounts to quote events. These are quoted estimates,
  never realized profit or a trade approval. DEX fees/price impact are already in
  router output; do not subtract estimated DEX fees a second time.
- Cache exact successful search segments only within a QuoteService scan, for a
  fixed numeric block, input amount and hop identity. A maximum of 256 entries
  bounds memory. Do not cache failures or moving block tags. Detailed candidate
  refresh and execution simulation remain uncached by this change.
- Report search cache hits separately from RPC attempts. Savings depend on shared
  segments; no fixed reduction is promised. This does not solve total daily quota
  consumption or modify limits.

No new own-capital execution path, contract deployment, signer, live start, VPS
change, production config edit or movement of funds is part of this development.

## Plan for the separate own-capital bot

1. **Validate quotes before funding.** On the laptop tomorrow fetch this branch
   into a separate worktree. Run local tests. With a bounded, explicitly selected
   RPC budget, replay representative large-loss routes at the exact same block.
   Check pool token0/token1, token decimals, factory/router/quoter identity, V3 fee
   tiers, liquidity/ticks or V2 reserves, and every hop's input/output. Compare
   batched quotes to detailed quotes and executor simulation on a historical fork.
   Pin block hashes and identify a reorg rather than comparing different states.
   A fork is a protocol check, not evidence of current executable profit.
2. **Measure route quality.** Retain both directions and all sampled sizes; record
   route IDs and coverage so many losing paths sharing a bad pool are visible.
   Check $5/$10/$25/$50/$100 where wallet balance, token units and liquidity permit.
   Validate liquidity filters and fair ranking offline before changing live search;
   preserve exploration so a previous losing quote does not permanently hide a route.
   Account for discovery/verification overhead in a sustainable UTC-day RPC budget.
3. **Compare funding models.** At identical route, block and size calculate both
   flash-loan and own-capital costs. Removing the premium is the only certain cost
   difference in that comparison; own-capital gas must eventually be independently
   estimated using its actual contract. Retain merchant share if applicable,
   conservative oracle conversion, slippage allowance, safety buffer and gas.
   A positive pre-gas number is not positive net. Target any strictly positive
   configured net floor that survives the safeguards; never force a daily trade.
4. **Build separately using reviewed components.** Create the own-capital repo
   after quote validation, derived from this architecture with attribution/history
   and lockfiles. Use a separate wallet, database, execution journal and service.
   Start on one supported low-cost network with liquid native USDC. Funds on one
   chain are not available on another; automatic bridging is outside this plan.
5. **Implement an own-capital atomic executor.** Existing Aave callback contracts
   cannot be made self-funded by setting the premium to zero. Add an explicit
   entry point and tests: allowlisted operator/routers/assets, bounded transferFrom
   or reviewed funded vault, fixed recipient, exact starting balance accounting,
   approval reset, reentrancy protection, deadline and per-hop minimum outputs.
   Revert the whole round trip unless ending balance covers starting capital plus
   the required incremental profit. Pre-existing treasury balances must not
   subsidize loss. Simulation and the operator's off-chain economics must include
   gas, since the token-balance check alone cannot guarantee USD net profitability.
6. **Balance-aware sizing and compounding.** Before each candidate, reconcile
   receipts and reserve in-flight capital; use at most the configured exposure
   fraction of available trading-token balance. Reserve native gas separately.
   Test smaller amounts instead of always spending the entire account. Retain
   realized trading surplus to make it available for later trades, with a maximum
   exposure cap and a withdrawal/pause control. Deposits are contributed capital,
   not profit. Track native gas depletion, failed/reverted gas, merchant payouts,
   withdrawals, and hosting/RPC costs separately. Extra deposits do not prove
   compounded returns; a growing token balance can still lose money after gas.
7. **Release gates.** Local regression tests, adversarial contract tests, historical
   fork comparisons and current no-broadcast simulation must pass. Test loss,
   stale/future prices, partial liquidity, zero/dust profit, decimals, malicious
   callbacks, approvals, pause, duplicate nonce and crash recovery. Then use a
   small, explicitly authorized live trial with spending limits and no guarantees
   of a successful or profitable trade. Never store the keystore password in code.

## Tomorrow's rollout

First inspect both worker status and quota, without starting another signer using
an existing wallet. Review the branch and test results on the laptop. Keep current
VPS code unchanged while validating quotes. Review a concrete own-capital contract
and wallet allocation before funding/deployment. Update the VPS only after stopping
its worker, saving a consistent DB backup and rollback commit, then validating the
new source. Never roll back financial state when rolling back code.

## Remaining investigations

- Very large losses: illiquid pools versus integration defect remains unproven.
- Endpoint-only sizing and restart-reset route coverage may miss opportunities.
- Daily quota includes much more than quote calls; prior logs exhausted local caps.
- Known npm compiler/tool dependency advisories need a separate pinned fix/retest;
  this branch does not change the compiler or claim those advisories are resolved.
- No evidence here guarantees daily profit, a minimum monthly return, or continuous
  current VPS uptime. Only receipts and reconciled accounting can establish earnings.

## Validation of this branch

On December 14, 2026, the clean development worktree used Python 3.12.16 and the
existing lockfiles. Contract artifact compilation completed without a tracked
artifact change. All 138 Python tests and 15 Solidity unit tests passed; Ruff and
whitespace checks passed. Two Python dependency deprecation warnings remain.
Tests use synthetic RPC responses and local EVMs: there was no historical archive
replay, live quote request, signing, broadcast, own-capital contract or live worker.
Nine new cases cover shared-prefix reuse, independent amount/block/fee/service
keys, uncached execution quotes, moving-block/failure handling, six/eighteen-decimal
reporting, premium rounding and partial sample retention.
