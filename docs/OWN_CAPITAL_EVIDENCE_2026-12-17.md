# Bounded research and verification — 17 December 2026

The [implementation and operator commands](OWN_CAPITAL_EXPANSION_2026-12-17.md)
describe the new unsigned laboratory. Machine-readable public market evidence is
preserved in [the six-chain report](evidence/own-capital-discovery-2026-12-17.json).
It contains exact blocks/hashes, pool outcomes, sampled routes, quoted amounts,
cost bounds, request counts and SHA-256 references to the complete local reports.
No private provider URLs, keys or wallet credentials are included.

## Six-network scan

Command:

```sh
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 8453 42161 10 43114 137 1 \
  --rpc-limit 200 --total-rpc-limit 1200 --pool-checks 8 --routes 2 --refine 0
```

Each network sampled two routes at all eight requested sizes: 1, 5, 10, 25, 50,
100, 250 and 500 USDC. Every network completed its selected window with a stable
canonical block and usable oracle observations. Requests were sequential, without
batching or retries. Actual usage: **827 request items**, below the 1,200 cap.
No rate limits occurred. Initial diagnostic Base/Arbitrum runs used another 248
requests; they revealed an incorrect new Router02 getter, fixed against official
source before the six-chain run. Those earlier files remain in local evidence.

| Network | Block | Accepted pools | Generated routes | Samples | Best gross surplus (USDC) | Optimistic net bound before real gas (USD) | Requests |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Base | 71557111 | 7 | 42 | 16 | -0.002657 | -0.10697330 | 135 |
| Arbitrum | 534119566 | 7 | 42 | 16 | -0.001719 | -0.10582131 | 135 |
| OP | 160951539 | 7 | 42 | 16 | -0.105003 | -0.21398864 | 138 |
| Avalanche | 103352889 | 7 | 42 | 16 | -0.328953 | -0.44816860 | 139 |
| Polygon | 99197594 | 8 | 56 | 16 | -0.017500 | -0.12185063 | 141 |
| Ethereum | 26649348 | 7 | 42 | 16 | -0.002964 | -0.10729447 | 139 |

Each displayed best sample uses **1 USDC**, not the largest research principal.
Bounds are rounded downward here; exact decimals are in JSON. DEX fees/impact are
already in quoted output. Bounds additionally deduct configured merchant share,
per-hop slippage allowance, oracle valuation uncertainty and the $0.10 safety
buffer, using an explicitly labelled one-wei gas placeholder. Because they are
negative even with effectively free gas, actual gas cannot rescue these samples.
They are **not** exact executable net estimates after real gas.

Totals: **96 samples, zero quote-positive, zero promising, zero executor-simulated,
zero economically eligible, zero live-ready and zero realized-profitable**. No
candidate warranted an actual executor gas estimate or simulation. No mainnet
own-capital deployment was supplied or verified. Full net after all actual costs
therefore remains unavailable, rather than fabricated.

The initial window explores USDC/wrapped-native pools across the compatible
venues; it verifies code and decimals of the added tokens but does not establish
liquidity for every added intermediate-token pair. Generated routes are possible
cycles, not all quoted. Rotate windows to inspect additional pairs; the search
is intentionally bounded and cannot establish absence of arbitrage everywhere.

## Additional intermediate-token window

A distinct `--pool-offset 14 --pool-checks 6 --routes 1` window checked USDC/DAI
on Base and Arbitrum with a separate 180-item per-chain / 360-total cap:

```sh
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 8453 42161 --rpc-limit 180 --total-rpc-limit 360 \
  --pool-offset 14 --pool-checks 6 --routes 1 --refine 0
```

Both networks accepted six pools, generated 30 routes and sampled one route at
eight sizes. Actual usage was 109 requests each, **218 total**. Base block 71559036
had best quoted surplus -0.221593 USDC (optimistic cost bound -$0.33589790);
Arbitrum block 534120906 had -0.002598 USDC (bound -$0.10671405). No positive
gross quote or promising candidate appeared. These are bounded samples, not a
ranking of every available route. The
[additional public evidence](evidence/own-capital-dai-window-2026-12-17.json)
records the exact pool/route identities and block hashes.

Across the two corrected research windows: **112 samples / 1,045 requests**, zero
positive gross quotes. Including the initial getter diagnostic: 1,293 total requests.
No executor simulation, mainnet transaction or live worker was started.

## Automated verification

- Python: **232 passed**, including original regressions and new registry, graph,
  sizing, identity/liquidity, manipulated-quote, stale-oracle, actual-calldata,
  gas-failure, reserve, reorg, late-expiry and quota tests.
- Solidity: **35 passed**, including both existing executor suites and two new
  nonstandard-funding token regressions. Transfer-tax funding and unexpected
  funding credits revert without spending treasury, marking intents or consuming
  the approved allowance. Treasury fuzz tests ran 256 cases per relevant test.
- Ruff: passed. `git diff --check`: passed.
- Two dependency deprecation warnings remain (`websockets.legacy` and Starlette's
  httpx TestClient integration); no test failures or skipped integration tests.
- Read-only safety review identified and resolved aggregate quota undercounting
  on optional-validation errors, freshness expiry during final RPCs, quota-body
  classification on HTTP 429 and loss of paid-for discovery evidence on errors.

Positive test fixtures are synthetic safety checks. No new historical fork replay
was run for these negative quotes. The prior Avalanche local replay and its
negative mixed-snapshot net scenario remain preserved, without live authorization.
