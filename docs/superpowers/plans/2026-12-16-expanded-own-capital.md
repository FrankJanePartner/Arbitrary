# Expanded own-capital discovery implementation plan

Continue from c5b7cec on codex/own-capital-lab-20261216. Preserve production
registries, VPS, previous evidence, signer controls and the $0.25/$0.10 economics.

- [x] Audit existing graph, quotes, executor, sizing and request accounting.
- [x] Research compatible additional venues/tokens using official deployments/ABIs.
- [x] Add a separate pinned laboratory catalog; reject unknown adapters/tokens.
- [x] Implement bounded identity/liquidity discovery, deduplicated bounded cycles,
  eight research sizes and adaptive bounded refinement with explicit outcomes.
- [x] Add optional read batching with per-item quota accounting and strict response IDs.
- [x] Add a no-signer multi-chain scanner and bounded continuous observation, preserving
  partial evidence, canonical block checks and total/per-chain request budgets.
- [x] Validate current candidates against the actual executeOwn transaction, artifact,
  immutable roles, caps, balance/allowance, same-block quotes, gas/fees/oracles and policy.
- [x] Define a fail-closed funding gate and lifecycle/accounting blockers. No live submission
  path is enabled merely by a quote, simulation, or historical replay.
- [x] Add adversarial/positive fixtures, run full Python/Solidity/lint/whitespace checks,
  review, document exact commands and coverage/blockers, commit completed changes.

No mainnet deployments, signing, token approvals/transfers or transaction broadcasts.
RPC research itself is bounded; downloaded metadata never becomes trusted config automatically.

Verification: 232 Python tests, 35 Solidity tests, Ruff and whitespace checks passed.
Bounded real reads: six-chain827 requests/96 samples; DAI-window218/16; no positive gross quotes.
Review fixed aggregate quota accounting, final freshness and HTTP429 quota classification.
Mainnet own-capital deployment and live lifecycle remain explicitly blocked; no signing/submission.
