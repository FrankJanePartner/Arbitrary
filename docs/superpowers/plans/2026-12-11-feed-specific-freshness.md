# Feed-specific freshness implementation plan

Goal: correct the verified Ethereum/Avalanche false-stale rejections without raising
the global fallback or touching the live VPS. Base: 2ae7ad6.

- [ ] Audit all twelve configured loan/native feeds against source metadata and a
  bounded sequential on-chain description/decimals/round probe; retain evidence.
- [ ] Add a separately checksum-pinned, explicitly reviewed feed-policy file bound
  to chain ID and exact proxy. No runtime metadata downloads. Global fallback stays 300.
- [ ] Carry independent native/loan round timestamps, limits, uncertainty and expiry
  through reads, cache checks, profitability and final pre-sign checks.
- [ ] Use native upper USD prices for gas reservations, loan lower USD for positive
  surplus and minimum-profit conversion, upper prices for losses/slippage. Preserve
  conservative gas settlement and distinguish it from point-valued financial reports.
- [ ] Clamp intent expiry to oracle validity and revalidate immediately before final
  simulation and synchronously inside the existing signing guard after network waits.
- [ ] Add boundary/mixed-feed/cache/uncertainty/expiry/invalid-round regression tests.
- [ ] Run Python/Solidity/lint checks, obtain read-only review, commit and push branch.
- [ ] Provide reviewed feed audit plus exact staged VPS update/rollback instructions;
  do not execute those commands or restart/unlock anything remotely.

Constraints: preserve existing architecture, simulation, slippage, nonce checks,
pause controls, receipt reconciliation and $0.10/$1/$1 trial caps. Heartbeat compliance
is an availability condition, not proof of a current economically safe USD price.
