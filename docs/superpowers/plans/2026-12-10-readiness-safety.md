# Readiness and safety plan

Retain the Python/Solidity architecture, registries, executor and SQLite journal.
Implement on codex/readiness-safety-20261210 under the user's 10 December scope.

- [x] Reproduce stale worker state and provider quota handling with regression tests.
- [x] Report OS lock ownership separately from persisted mode in CLI and dashboard.
- [x] Persist provider cooldowns, distinguish quotas from transient throttling, bound probes.
- [x] Retain successful head/scan/quote evidence and expose safe concrete rejections.
- [x] Add one-chain read-only RPC/balance probe and safe minimum-profit configuration.
- [x] Document seven-chain balances, deployment/market evidence, fee models and blockers.
- [x] Run Python, Solidity and bounded single-chain fork checks; record actual outcomes.

No mainnet broadcasts, deployment, live worker, secrets edits or transfers.
Preserve $0.10/transaction, $1/network/day and $1/global/day trial gas caps,
simulation, slippage, pause, stale-price checks and reconciliation.
Review: crashes, shared provider quotas, wrong-chain balances, secret-bearing errors,
extra L1/operator/pubdata fees. BNB/zkSync remain blocked without complete verification.
