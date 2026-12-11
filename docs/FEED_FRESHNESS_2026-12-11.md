# Feed-specific freshness and valuation — 11 December 2026

Base: `codex/readiness-safety-20261210`, commit `2ae7ad6`.
Review branch: `codex/feed-specific-oracle-freshness-20261211`.

The VPS worker, files, service, signer and contracts were not accessed or changed.
No live worker was started and no mainnet transaction was broadcast. No profitable
trade has been demonstrated. Historical Polygon economics failures are unchanged.

## Root cause

The supplied VPS evidence records Ethereum ETH/USD rejected at age 2,842 seconds
despite a 3,600-second published heartbeat, and Avalanche USDC/USD rejected at
71,887 seconds despite an 86,400-second heartbeat. A single 300-second setting was
used in `read_price`, then again through the minimum of two feed timestamps in cache
and net-profit checks. Extending only the initial read would still reject a valid
mixed-age native/loan pair later. The reported 1,102 rejected quotes per network
establish a validation failure, not proof of profitable missed trades.

## Reviewed feed audit

All twelve configured loan/native proxies were matched to source metadata and checked
sequentially on-chain: **48 total RPC requests**, eight per chain, no retries. Descriptions,
decimals (8), positive answers and round completion matched. These are point-in-time
compatibility/availability checks. Sources can change and must be reviewed again.

| Chain | Role / proxy | Source heartbeat (seconds) | Explicit maximum age | Source deviation | USD uncertainty allowance | Observed age |
|---|---|---:|---:|---:|---:|---:|
| Ethereum 1 | USDC `0x8fFfFfd4AfB6115b954Bd326cbe7B4BA576818f6` | 82800 | 82800 | 0.25% | 5% | 45926 |
| Ethereum 1 | ETH `0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419` | 3600 | 3600 | 0.5% | 2% | 111 |
| Arbitrum 42161 | USDC `0x50834F3163758fcC1Df9973b6e91f0F0F0434aD3` | 255 | 300 | 0.1% | 2% | 157 |
| Arbitrum 42161 | ETH `0x639Fe6ab55C921f74e7fac1ee960C0B6293ba612` | 1755 | 1755 | 0.05% | 2% | 28 |
| Base 8453 | USDC `0x7e860098F58bBFC8648a4311b374B1D669a2bc6B` | 86400 | 86400 | 0.3% | 5% | 78243 |
| Base 8453 | ETH `0x71041dddad3595F9CEd3DcCFBe3D1F4b0a16Bb70` | 1200 | 1200 | 0.15% | 2% | 312 |
| OP 10 | USDC `0x16a9FA2FDa030272Ce99B29CF780dFA30361E0f3` | 86400 | 86400 | 0.1% | 5% | 53753 |
| OP 10 | ETH `0x13e3Ee699D1909E989722E753853AE30b17e08c5` | 1200 | 1200 | 0.15% | 2% | 6 |
| Polygon 137 | USDC `0xfE4A8cc5b5B2366C1B58Bea3858e81843581b2F7` | 27 | 300 | 0.005% | 2% | 3 |
| Polygon 137 | POL `0xAB594600376Ec9fD91F8e885dADF0CE036862dE0` | 27 | 300 | 0.25% | 2% | 19 |
| Avalanche 43114 | USDC `0xF096872672F44d6EBA71458D74fe67F9a77a23B9` | 86400 | 86400 | 0.1% | 5% | 72507 |
| Avalanche 43114 | AVAX `0x0A77230d17318075983913bC2145DB16C7366156` | 120 | 300 | 0.1% | 2% | 4 |

The short-heartbeat entries retain the already selected 300-second application cap;
they were not increased. Longer entries are capped exactly at the reviewed heartbeat,
with no added grace. Ethereum USDC publishes 82,800 seconds in this snapshot, so it
was not assigned an assumed 86,400. Base's configured ETH proxy matches the directory's
**secondary** proxy, not its primary SVR proxy. Polygon's legacy MATIC description
maps to POL in the reference metadata. No addresses were replaced.

Sources and retained evidence:

- [Chainlink data model and timestamp guidance](https://docs.chain.link/data-feeds/overview)
  explicitly distinguish feed updates from application risk limits.
- Reference directory snapshots: [Ethereum](https://reference-data-directory.vercel.app/feeds-mainnet.json),
  [Arbitrum](https://reference-data-directory.vercel.app/feeds-ethereum-mainnet-arbitrum-1.json),
  [Base](https://reference-data-directory.vercel.app/feeds-ethereum-mainnet-base-1.json),
  [OP](https://reference-data-directory.vercel.app/feeds-ethereum-mainnet-optimism-1.json),
  [Polygon](https://reference-data-directory.vercel.app/feeds-matic-mainnet.json),
  [Avalanche](https://reference-data-directory.vercel.app/feeds-avalanche-mainnet.json).
- [Source audit](evidence/feed-source-audit-20261211.json) and
  [on-chain rounds/descriptions audit](evidence/feed-onchain-audit-20261211.json).

## Configuration and trust boundary

`config/oracle-feeds.yaml` is an explicit reviewed local policy, checksum-pinned in
`config/registry.lock.json` under `oracle_policy`. Its entries bind chain ID to exact
proxy and include maximum age, published heartbeat/deviation, expected decimals,
uncertainty allowance, sources, review date and rationale. The implementation never
downloads policy at runtime. The audit snapshots are evidence only; neither is loaded
by the bot. The values were selected explicitly after reviewing matching source and
on-chain identity fields. Changes require a human review and a new checksum.

Startup fails on a missing/tampered policy file, duplicate binding, missing configured
loan/native feed, or an entry outside that set. Existing deployment-address registry
digests remain unchanged. `.gitattributes` pins the policy file to LF on Windows and Linux.

The global `Policy.price_max_age` default remains **300**. It is a fallback for
unreviewed/legacy direct snapshots, not an override of reviewed feed limits. Changing
it does not silently change the reviewed twelve feeds. To tighten a particular feed,
edit its `max_age_seconds`, document the reason and re-pin the policy checksum after
review. Model validation forbids a limit above `max(300, published heartbeat)` or an
uncertainty allowance below twice the published deviation. No web control edits feeds.

To calculate the policy digest after a reviewed edit (development only):

```sh
python - <<'PY'
import hashlib
from pathlib import Path
print(hashlib.sha256(Path('config/oracle-feeds.yaml').read_bytes()).hexdigest())
PY
```

Update only `oracle_policy.sha256` in `registry.lock.json` to that reviewed digest.
Do not run a metadata-to-policy regeneration job.

## Consistent validity and conservative valuations

Each price snapshot carries two independent feed observations. The same predicate
checks each feed's timestamp/limit during cache reuse, profit evaluation, initial and
final simulation, and the synchronous pre-sign guard after nonce/network waits.
The minimum combined `updated_at` is retained for historical display only; it no
longer falsely rejects a valid older USDC round because the native feed has a shorter
limit. Expired cache values are reread and validated, never relabeled fresh.

Intent deadlines are also capped to the earliest feed expiry, allowing the existing
contract deadline to reject a transaction included after the snapshot's validity
window. Final simulation and signing still retain pause, policy, deadline, signer,
nonce, budget and reconciliation safeguards. Future/missing timestamps, nonpositive
answers, incomplete rounds and changed decimals remain blocked. L2 sequencer outage,
unknown start time, future timestamps, incomplete rounds and recovery grace remain
blocked. OP/Base funded-execution fee certification is still unresolved and gated.

Valuation intervals are explicitly configured **risk allowances**, not statistical
confidence intervals or guaranteed market-price bounds. This change selects a 2%
allowance for native and short-heartbeat loan feeds and 5% for long-heartbeat USDC.
They exceed twice the published deviation and add substantial room beyond the feed's
update trigger. They do not eliminate depeg, market-gap, oracle failure, delayed
updates, wrapped-asset or extreme-volatility risk. Heartbeat compliance is only a
necessary availability condition, never certification of economic safety.

Given midpoint price `P` and allowance `u`:

- Gas liability and daily reservations use native `P*(1+u)`.
- Positive customer token surplus converts at loan `P*(1-u)`; negative surplus uses
  `P*(1+u)` so losses are not understated.
- Slippage allowance uses the upper loan valuation; the on-chain minimum-profit
  conversion uses the lower loan valuation. Existing merchant deductions, safety
  buffer and DEX-fee-inclusive quotes remain in the calculation.
- The gas-wallet USD reserve floor uses the lower native valuation and rounds up.
- Metadata retains the native upper valuation. Finalized daily-budget settlement and
  cancellation cap/reservation calculations use the same `max(midpoint, upper)` helper.
  Legacy pending records lacking an upper valuation retain their old snapshot basis;
  they are not rewritten or erased by this task.
- Financial receipt reports retain the historical point-valued submission snapshot
  and label it as such. `gas_budget_usd` separately records conservative budget cost;
  it may exceed reported point-valued `gas_usd`. Budget use is not real-time USD P&L.

The $0.10 gas/transaction, $1/network/day and $1/global/day live ceilings remain
unchanged. These USD gates use conservative configured valuations; they cannot
guarantee nominal dollar ceilings if market prices move outside the allowances.

## Diagnostics and checks

`flasharb oracle-status --chain ID` checks one configured chain, at most eight
requests, no retries, no signer and no worker. It reports proxy, round IDs, age,
effective limit/source, expiry, uncertainty and valuation interval. A passing result
is labeled `ORACLE_CHECKS_PASS`, not trading readiness. Existing per-route rejection
payloads retain specific oracle details. Eligible-candidate economics also expose
`oracle_uncertainty_usd` and the gas valuation buffer (already included in gas cost).

```sh
.venv/bin/flasharb oracle-status --chain 1
.venv/bin/flasharb oracle-status --chain 43114
```

Regression coverage includes the two VPS ages, inclusive boundaries, mixed feed ages,
cache expiry, missing/future/invalid rounds, policy tampering, price-bound economics,
expiry during nonce waits and immediately before final simulation, upper-valued
receipt settlement and the cancellation budget boundary. Local profitable fixtures
are synthetic tests, not evidence of market profit. No production configuration or
VPS files were changed. Exact operator-only update/rollback steps are in
[VPS_ORACLE_UPDATE.md](VPS_ORACLE_UPDATE.md).

## Recorded verification

- `pytest -q`: **129 passed**, with two dependency deprecation warnings.
- `ruff check src tests scripts`: passed.
- `git diff --check`: passed.
- `npm run contracts:test`: **15 passed**, including 256 randomized treasury cases.
- Fresh read-only review identified the cancellation valuation mismatch; the shared
  valuation helper and boundary tests address it. No further blocker was identified.
- Protocol/network forks were not rerun: no Solidity code changed. The existing
  local-worker fork harness now copies reviewed policies to chain 31337 without
  changing their freshness or uncertainty limits, with a regression check. Its
  mainnet-refusal guards remain intact. No live profitability claim is made.
