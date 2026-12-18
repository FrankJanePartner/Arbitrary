# Expanded own-capital laboratory — 17 December 2026

The [execution lifecycle supplement](OWN_CAPITAL_LIFECYCLE_2026-12-17.md) adds the
disabled-by-default signer/journal/reconciliation path, deployment preparation and
restricted Aerodrome support. Its current blockers and updated commands supersede
the earlier engineering blockers below; historical scan evidence stays unchanged.

Continue from `c5b7cec` on `codex/own-capital-lab-20261216`. This supplements
[the original laboratory report](OWN_CAPITAL_LAB_2026-12-16.md); previous evidence
and the flash-loan production configuration remain intact. Nothing here enables
own-capital trading, changes the VPS, approves tokens, signs or broadcasts.

## Architecture and coverage

The five-pool limit came from a single USDC/wrapped-native pair, four Uniswap V3
fee tiers and one V2 venue. The original DFS already supported two/three swaps;
the narrow registry and exhaustive graph generation limited practical discovery.
The new path reuses `QuoteService`, the V2/original-V3/Router02 adapters,
feed-specific oracle policy, economics, RPC storage and `OwnCapitalExecutor`.

`config/lab/markets.json` and its SHA-256 lock are a separate, reviewed research
catalog. They augment deep copies of the production registry. They never modify
`config/chains`, production integrity hashes, enabled flags or executor addresses.
Downloaded metadata is not trusted or fetched at runtime. Every catalog addition
records its primary sources. An address in this catalog is documentary coverage,
not proof of liquidity or approval for live use.

| Chain | Existing tokens | Additional intermediate tokens | Compatible additional venues |
| --- | --- | --- | --- |
| Base 8453 | USDC, WETH | DAI (18), USDbC (6) | Sushi V2, Sushi V3, Pancake V3 |
| Arbitrum 42161 | USDC, WETH | DAI (18), USDC.e (6) | Sushi V2, Sushi V3, Pancake V3 |
| OP 10 | USDC, WETH | DAI (18), WBTC (8) | Sushi V2, Sushi V3 |
| Avalanche 43114 | USDC, WAVAX | DAI.e (18), BTC.b (8) | Sushi V2, Sushi V3 |
| Polygon 137 | USDC, WPOL, WETH | DAI (18), WBTC (8) | Sushi V2, Sushi V3 |
| Ethereum 1 | USDC, WETH | DAI (18), WBTC (8) | Sushi V2, Sushi V3 |

Sushi V2 uses the standard Router02 address-path ABI (kind 0). Sushi/Pancake V3
use original V3 `exactInputSingle` with deadline (kind 1), and QuoterV2's tuple
input/four-result output. Existing Uniswap SwapRouter02 uses kind 2. Pancake V3
uses tiers **100/500/2500/10000**, not Uniswap's 3000 tier. Pancake's wider
`slot0.feeProtocol` is decoded without truncation. Router02 exposes inherited
`factory()`, despite its constructor parameter being named `factoryV3`:
[router source](https://github.com/Uniswap/swap-router-contracts/blob/main/contracts/SwapRouter02.sol),
[inherited getter](https://github.com/Uniswap/v3-periphery/blob/main/contracts/base/PeripheryImmutableState.sol).

Primary deployment/ABI sources are pinned as links in the catalog:
[Sushi V2 deployments](https://github.com/sushiswap/v2-core/tree/master/deployments),
[Sushi V3 deployments](https://github.com/sushiswap/v3-periphery/tree/master/deployments),
[Sushi V3 factories](https://github.com/sushiswap/v3-core/tree/master/deployments),
[Pancake deployments](https://developer.pancakeswap.finance/contracts/v3/addresses),
[Pancake router ABI](https://github.com/pancakeswap/pancake-v3-contracts/blob/main/projects/v3-periphery/contracts/interfaces/ISwapRouter.sol).
Token identity sources include the
[Aave address book](https://github.com/bgd-labs/aave-address-book/tree/main/src),
[OP token data](https://github.com/ethereum-optimism/ethereum-optimism.github.io/tree/master/data)
and [Sushi maintained token lists](https://github.com/sushiswap/list/tree/master/lists/token-lists/default-token-list/tokens).

The following remain unsupported, with no placeholder routes or addresses:

| Protocol | Blocker |
| --- | --- |
| Aerodrome / Velodrome classic | Route structs include stable/factory fields; existing address-array adapter is incompatible. [ABI](https://github.com/aerodrome-finance/contracts/blob/main/contracts/interfaces/IRouter.sol) |
| Camelot | Referrer-bearing V2 methods and Algebra V3 require different interfaces and verification. [Deployments](https://docs.camelot.exchange/contracts/arbitrum/one-mainnet/) |
| Trader Joe / LFJ LB | Bin-step/version paths and LB-specific liquidity/quote requirements. [Swap guide](https://developers.lfj.gg/guides/swap-tokens) |
| Curve Router NG | Route arrays, pool indices and swap parameter matrices need a dedicated adapter. [Router documentation](https://resources.curve.finance/developer/router/curve-router-ng) |

Tokens are an explicit small allowlist, not automatically discovered. Decimal and
code checks reject mismatches; venue/router/quoter factory bindings and pool
factory/token/fee identity are checked at a pinned block. V2 reserves must be
nonzero; V3 needs a valid unlocked price and nonzero active liquidity. Both token
balances must clear a unit-normalized floor. These filters do **not** certify USD
depth, tick-range depth, absence of transfer taxes/rebasing, bridge safety or future
upgrades. Those remain manual token-behavior review and final simulation gates.

Supported routes are closed USDC two-hop cross-pool/cross-DEX cycles and three-hop
triangles, entirely on one chain. No repeated pool or repeated intermediate token,
no bridges or arbitrary calldata. Deduplication is case-insensitive. Generation
stops at 256 routes / 5,000 edge visits by default. Discovery examines a bounded
rotating pool-task window; a single run does not cover every catalog pair/tier.

## Costs, sizing and honest stages

Research sizes default to 1/5/10/25/50/100/250/500 USDC. Decimal conversion is exact;
duplicate, nonfinite, excessive-precision and above-ceiling amounts are rejected.
They are hypothetical and grant no funding authority. At most two default adaptive
midpoints refine neighboring samples around the best observed conservative cost
bound. Refinement stays below the requested ceiling and never extrapolates that
larger principal will be better. No positive observed cost bound means no refinement.

The quote output already includes pool swap fees and price impact. Discovery
deducts merchant share, compounded per-hop slippage, oracle uncertainty and the
$0.10 buffer to calculate an **optimistic net upper bound before real gas**. Its
one-wei gas placeholder is explicitly labelled; this bound can reject candidates,
but cannot certify executable net profit. `economically_eligible` remains false
until actual executor validation. No USD gas estimate or exact net is invented
when a deployment or usable simulation is missing.

The validator requotes at a fresh block and verifies every pool identity again.
It checks a separately supplied own-capital deployment's exact runtime hash and
compiled executable bytes (only compiler-declared immutables are masked), expected
roles/merchant rate, absence of pending ownership transfer, pause, token/router
allowlists, trade cap, actual USDC balance/allowance and unused intent. It builds
the actual `executeOwn` calldata with nonzero per-hop minimums and deadline.

It runs unsigned `eth_call`, estimates that transaction's gas, adds a 25% gas-limit
margin and conservative fee cap, then reevaluates the existing economics. Gas
pricing inputs use the pinned block and fee-history reward, rather than a different
latest snapshot. Arbitrum's gas estimate includes L1 posting gas. OP/Base include
buffered L1 upper-bound and operator oracle estimates; a guaranteed enforceable
OP total-fee hard cap remains unproven and explicitly blocks live readiness.

The validator simulates again after raising the on-chain customer profit minimum,
and reestimates gas until the minimum covers the final decision (maximum three
iterations). A failed gas estimate, incomplete oracle, stale head, expiry or reorg
fails closed. Canonicality is checked and wall-clock head/oracle/deadline freshness
is checked after the last awaited RPC. Actual operator native gas balance must cover
the fee estimate and the configured remaining USD reserve. The executor atomically
returns principal plus positive customer token profit after merchant share; existing
treasury cannot fund a losing route. USD net after gas is an off-chain requirement.

The lab refuses a policy weaker than $0.25 minimum net, $0.10 safety, $0.10 per
transaction, $1 per network/day and $1 globally/day. The latter daily budgets still
need own-capital reservation/reconciliation before signing; this scanner cannot
spend them. Existing oracle, sequencer, slippage, gas, pause and replay protections
are preserved. Heartbeat compliance is not proof that the oracle's price is
economically safe; reviewed uncertainty allowances are not guaranteed bounds.

| Stage | Meaning |
| --- | --- |
| quote-positive | Same-token quoted output exceeds principal, before other costs. |
| promising | Optimistic conservative rejection bound clears policy; needs real gas and simulation. |
| simulation-positive | Real identified `executeOwn` eth_call returned successfully with positive customer minimum; a later policy-minimum check can still fail. |
| economically eligible | Actual calldata simulation, route-specific fees, costs, capital and final freshness/canonicality checks pass. This is ephemeral evidence. |
| live-ready | Always false in this lab; separate audited execution lifecycle and explicit approval required. |
| realized-profitable | Always false for quotes/simulations. Requires canonical successful receipts, verified principal/profit deltas and all actual fees. |

## RPC use and evidence

Requests are sequential across networks. `--rpc-limit` bounds request **items** per
chain across the whole invocation; `--total-rpc-limit` bounds the sum across chains
and observation cycles, including failed attempts and optional candidate validation.
Existing persistent local per-chain UTC quotas/cooldowns are shared with other
local bot operations through the configured store. Provider account quotas may be
shared across chains and use different credit weights; these counters cannot know
that provider-wide balance. Use smaller limits when credits are scarce.

No retries are made by the laboratory scanner/validator. Rate limits persist
backoff; explicit provider quota exhaustion persists at least one hour (or longer
Retry-After). Optional read batches are capped at 20, account for every item,
validate response IDs and never retry or silently fall back. They reduce HTTP
round trips, not billed request items. Batch support must be confirmed with the
provider before using `--batch-reads`.

Pinned-block contract reads reuse the existing bounded RPC cache; a changed head
clears it. Search segments cache only successful results for that block and scan.
Candidate validation uses a fresh QuoteService and fresh head. Discovery reserves
40% of its request budget for quotes/evidence rather than exhausting it on pools.
Slow runs can expire; partial evidence stays visible but cannot authorize anything.

Each pool task and considered route/size receives a reasoned outcome. A budget stop
is persisted, never filled with invented data. Missing markets are reported as absent,
not liquid. Compact JSON summaries go to stdout. Detailed JSON gets a unique,
exclusive-created timestamped file in ignored `data/own-capital-lab/`; prior files
are never overwritten. Reports contain public route/feed identity and sanitized
error types, never provider URLs, private keys or provider error text.

## Operator commands (local WSL laboratory only)

Use this checkout and its existing privately configured RPC environment. Do not
copy a keystore into the lab. Verify branch/worktree before updating; preserve user
changes. No production VPS update/restart is part of this task.

```sh
cd ~/Arbitrary
git status --short --branch
# Expected branch: codex/own-capital-lab-20261216
.venv/bin/pytest -q
npm run contracts:test
.venv/bin/ruff check .
git diff --check
```

Bounded initial research prioritizing Base and Arbitrum, eight amounts, up to 600
request items total. Rotate pool windows with `--pool-offset`; a route bound can
also end the search early. These commands do not unlock, sign, approve or submit:

```sh
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 8453 42161 --rpc-limit 300 --total-rpc-limit 600 \
  --pool-checks 12 --routes 4 --refine 2

# Six networks, bounded total; process one network at a time.
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 8453 42161 10 43114 137 1 \
  --rpc-limit 200 --total-rpc-limit 1200 --pool-checks 8 --routes 2 --refine 0

# Two observations 240 seconds apart; 600 total, not 600 each cycle.
.venv/bin/python scripts/own-capital-lab.py observe \
  --chains 8453 42161 --cycles 2 --interval 240 \
  --rpc-limit 300 --total-rpc-limit 600 --pool-checks 6 --routes 1 --refine 0
```

Candidate validation requires an **already independently verified own-capital**
deployment manifest. Do not reuse a flash-loan executor address. Build/test the
contract first to obtain `contracts/out/OwnCapitalExecutor.sol/OwnCapitalExecutor.json`.
Supply a private local JSON file with these required fields and real public values:
`chain_id`, `executor`, `codehash` (exact deployed runtime Keccak), `funder`,
`operator`, `merchant`, `merchant_fee_bps`. `approved_principal_raw` defaults to zero.
It records separate prior approval; entering a number is not an approval workflow.
No deployment manifest is shipped because no mainnet deployment has been verified.
Invalid/missing deployment, pause, balance or allowance blocks real-state simulation;
no state overrides, fake funding or substituted gas estimates bypass those blockers.

```sh
# Choose explicit saved discovery evidence and route/sample indices.
read -r -p 'Discovery JSON path: ' REPORT
read -r -p 'Verified own-capital deployment JSON path: ' DEPLOYMENT
.venv/bin/python scripts/own-capital-lab.py validate \
  --report "$REPORT" --deployment "$DEPLOYMENT" \
  --route 0 --sample 0 --rpc-limit 160

# Or validate the best promising candidate automatically within discovery's cap:
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 42161 --rpc-limit 300 --total-rpc-limit 300 \
  --pool-checks 8 --routes 2 --deployment "$DEPLOYMENT" --validate-candidates 1

read -r -p 'Validation JSON path: ' VALIDATION
.venv/bin/python scripts/own-capital-lab.py funding-gate \
  --report "$VALIDATION" --deployment "$DEPLOYMENT"

# Read-only status of the existing flash-loan worker; does not start it.
flasharb status
pgrep -af '[f]lasharb run --live' || true
```

## Funding gate, operational requirements and unresolved security work

The gate always returns `funding_allowed:false`, `live_ready:false` with concrete
blockers. It does not interpret a successful synthetic replay or edited report as
authorization to spend. No own-capital submission command exists in this tool.

Before any future separately approved live trial:

1. Review standard token behavior, bridge/upgrade controls and exact router bytecode;
   confirm pool depth with fresh quotes and actual execution at the proposed size.
2. Review and deploy the separate own-capital artifact under a new explicit approval.
   Constructor fixes funder, operator, merchant and merchant bps; contract starts
   paused. Verify chain, code/immutables and ownership; set limited token caps and
   router/token allowlists under separate administrative approval.
3. Use a dedicated limited-balance funder/operator arrangement, separately approved
   USDC principal and native gas on that exact chain. Approvals must be bounded and
   revocable. No existing funded wallet is automatically a trading wallet. Deployment
   cost is unmeasured and needs a current gas estimate; historical replay gas is not
   a deployment estimate. Each trade needs independently estimated gas plus reserve.
4. Integrate an own-capital intent/nonce journal with one in-flight spend reservation
   per funding asset/wallet, cross-process nonce locking and idempotent recovery.
   The current flash-loan transaction manager's callback, recipient and P&L metadata
   cannot simply be reused. Preserve emergency pause and safe signer controls.
5. Reserve principal and conservative gas against approved capital, maximum loss,
   $1 network/day and $1 global/day budgets before signing. Handle pending/replaced/
   dropped/reverted transactions without releasing reservations prematurely.
6. Rerun complete route/fee/oracle/pause/balance/allowance/nonce/deadline checks before
   signing. Bound actual fees; OP/Base hard-cap limitations remain a blocker. Price
   movement, adversarial ordering/MEV and oracle errors remain possible despite a
   successful simulation. Do not present simulation as guaranteed profit.
7. Verify canonical receipts and own-executor event/intent/asset/principal identities,
   merchant/customer balance deltas, gas and applicable L1/operator fees. Reconcile
   replacements/reorgs and actual realized USD P&L before allowing subsequent trades.
   Contract token profit alone does not establish realized profitability after gas.

No deployment, allowance, funding or live-trading approval is requested by these
research commands. The existing Avalanche historical replay remains synthetic
evidence with negative mixed-snapshot estimated net, not a demonstrated live profit.

## Verification and observed research

The final test results and bounded scan measurements are recorded in the
[companion evidence note](OWN_CAPITAL_EVIDENCE_2026-12-17.md). Synthetic positive fixtures test safety and reporting paths; they are
never counted as market opportunities. No new historical fork replay was needed for
negative gross quotes, and no profitable live trade has been demonstrated.
