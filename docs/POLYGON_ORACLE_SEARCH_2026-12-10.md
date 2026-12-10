# Polygon oracle diagnosis and bounded search — 10 December 2026

No broadcast, live worker, deployment, secret edit or funds movement. Work remains on
`codex/readiness-safety-20261210`; existing uncommitted work was preserved.

## Feed audit

The current audit used **11 RPC attempts**, with no retries, at block **98795961**.
Reference wall time: **2026-12-10 10:44:06 UTC** (11:44:06 Africa/Lagos). All proxies
returned 8 decimals, positive answers, nonzero timestamps and `answeredInRound >= roundId`.

| Intended price | Configured proxy | On-chain description | updatedAt UTC | Age at reference time | Round validity / freshness |
|---|---|---|---|---:|---|
| USDC/USD | `0xfE4A8cc5b5B2366C1B58Bea3858e81843581b2F7` | USDC / USD | 10:43:52 | 14 seconds | Valid; passes 300-second guard |
| Native POL / WPOL USD value | `0xAB594600376Ec9fD91F8e885dADF0CE036862dE0` | MATIC / USD | 10:44:06 | 0 seconds | Valid; passes guard; reference metadata identifies base asset POL |
| WETH underlying ETH/USD | `0xF9680D99D6C9589e2a93a78A04A279e509205945` | ETH / USD | 10:43:46 | 20 seconds | Valid; passes guard |

The [Chainlink reference directory](https://reference-data-directory.vercel.app/feeds-matic-mainnet.json)
matches each proxy and its intended USD pair. In particular its POL base-asset metadata
explains the legacy MATIC description; no replacement feed was guessed. Polygon's
[official migration information](https://support.polygon.technology/support/solutions/articles/82000912582-please-provide-migration-information-for-defi-protocols-and-dapps-on-different-networks)
also describes the native-token/pool upgrade. Directory metadata reports `heartbeat: 27`
for all three entries. We did not use that field to alter policy or infer permission to
accept older/future rounds. **The existing 300-second freshness ceiling and strict
future-timestamp, positive-answer and complete-round checks are unchanged.**

Full raw round fields, descriptions, decimals, reference metadata and source URLs are
in [oracle evidence](evidence/polygon-oracles-20261210.json).

## Why the old report rejected prices

The original `data/simulation-137.json` was preserved as
`data/simulation-137-before-oracle-fix-20261210.json` before replacing it with new results.
Five additional RPC attempts checked the exact old block **98795818**:

| Feed | updatedAt (Unix seconds) | Age at old block timestamp 1796899234 | Age at report completion 1796899251 |
|---|---:|---:|---:|
| USDC | 1796899234 | 0 seconds | 17 seconds |
| POL / WPOL | 1796899215 | 19 seconds | 36 seconds |
| ETH / WETH | 1796899228 | 6 seconds | 23 seconds |

None was actually stale at that block. The old worker captured `now` before registry
verification, discovery and quote work, then passed that old time to `prices()`.
An oracle round newer than that snapshot was rejected by the strict future-round
condition, under the same generic message as a stale round. The current head audit
also observed a block timestamp three seconds ahead of its host reference time.
The old report did not retain its validation timestamp, so its exact failed comparison
cannot be proven retrospectively. The timing defect is reproduced by a regression:
a round timestamp of 1005 must be validated at quote-completion time 1010, rather than
the old scan-start time 1000. Truly future rounds still fail.

The worker now refreshes its wall-clock reference immediately before initial price
validation and after candidate refresh. Cached conversion prices are revalidated for
freshness before reuse. Structured oracle failures retain token/feed, block, round IDs,
answer, decimals, update time, validation time, age, freshness ceiling, and specific
reasons (`stale`, `future_timestamp`, `missing_timestamp`, `nonpositive_answer`, or
`incomplete_round`). No timestamp grace period or freshness relaxation was added.

## Why `last_quote` and decisions were null

Raw quotes were emitted only after price conversion. An oracle exception therefore
discarded already obtained quote evidence. The exception observation stored only a
generic rejection, and the simulation helper extracted `.get("decision")` from each
observation, producing `[null, null]` when economics had never been evaluated.

Now the raw quote is recorded before conversion. Each started route gets exactly one
terminal outcome with stable ID, route/hops, input/output when available, stage,
reasons, oracle diagnostics when applicable, and initial/final executor-simulation
status. `decisions` contains structured outcomes with an explicit `not_evaluated`
economics status and reason instead of null entries. Partial outcomes survive quota
aborts. Refreshed candidate quotes and fee estimates are retained separately when
those stages are reached.

## Broader real-market search

Command run, with an isolated temporary observation database and no signer:

```sh
.venv/bin/python scripts/simulate-chain.py --chain 137 --routes 48 --rpc-limit 360 --out data/simulation-137.json
```

At block **98796116**, the search found 15 pools, selected 48 of the 290 available
USDC-starting routes, and made **96 loan-size quotes**. It used **203 of 360 allowed
HTTP attempts**, no retries, no throttles, no RPC errors, and 16 cached contract reads.
The aggregate local daily counter ended at 539/10,000. Oracle diagnostics cost another
16 requests separately; off-chain metadata retrieval does not consume Polygon RPC.

All **48 route outcomes** rejected with `gross_does_not_cover_flash_loan_fee`.
There were **zero oracle rejections, zero routes reaching executor simulation, and
zero routes with evaluated positive full net profit**. This is a bounded window,
not an exhaustive search or proof that every Polygon route is unprofitable.

Best quoted route in this window: **USDC → WPOL → WETH → USDC**, using the retained
route ID `72f09aad220de2b243e61ce5de0f7ac7d59aa3240a0c4b282054a913cfc7c97f`.

| Item | USD / amount |
|---|---:|
| Loan input | 100 USDC |
| Quoted output, after DEX fees and price impact | 99.666157 USDC |
| Gross USD difference | −0.33381298417587 |
| Flash-loan premium | 0.0499955045 |
| Merchant share | 0 (negative surplus) |
| Compounded slippage allowance | 0.59674808700032301703304 |
| Safety buffer | 0.10 |
| Gas / applicable extra fees | Not estimated: rejected before executor simulation |
| Net **upper bound before gas** | **−1.08055657567619301703304** |

The full net after nonnegative gas costs would be no greater than that negative upper
bound. This is not a complete gas estimate, executable profit estimate or earned P&L.
No promising candidate justified spending RPC calls on executor gas simulation.
The $0.10/transaction, $1/network/day and $1/global/day live gas caps are unchanged.

The [full search evidence](evidence/polygon-search-48-20261210.json) retains all routes,
quote outputs, known costs, rejection reasons and explicit simulation status. The
local `data/simulation-137.json` contains the same bounded-search result.

## Regression checks and repeat command

Fresh/stale boundary rounds, future/missing timestamps, quote retention after oracle
failure, refreshed time after slow discovery, and structured unevaluated decisions
have regression coverage. Quota-abort tests verify exactly one terminal route record
and retained partial helper results. **109 Python tests and 15 Solidity unit tests
passed**; Ruff and `git diff --check` passed. Python reported two dependency deprecation
warnings. The fresh read-only code review found no further safety blocker.

To repeat the same bounded window later:

```sh
cd /home/jpartner/Arbitrary
.venv/bin/python scripts/simulate-chain.py --chain 137 --routes 48 --rpc-limit 360 --out data/simulation-137.json
.venv/bin/pytest -q
```

Use `--route-offset 48` only when choosing to spend a new budget on the next route
window. Every invocation pays its own registry/discovery overhead. Simulation helpers
do not change production mode/pause/policy or start the live worker; requests do count
toward the persistent local allowance. No real-transaction approval is requested here.
