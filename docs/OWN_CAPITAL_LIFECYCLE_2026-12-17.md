# Own-capital lifecycle and deployment readiness

This extends `6e81404` on `codex/own-capital-lab-20261216`. Production VPS files,
workers, secrets, flash-loan contracts and enable flags were not changed. No real
assets were signed for, approved, deployed, transferred or broadcast. Synthetic
fixtures and isolated forks are compatibility/safety evidence, not earned profit.

## Implemented engineering

- `own_capital/journal.py`: separate SQLite intents, nonce lanes, approval replay
  records, signed attempts, audit events, financial metadata and performance.
  `BEGIN IMMEDIATE` serializes reservations and signing across independent database
  connections/processes. One unresolved lane per chain/operator; principal holds
  sum across that funder/asset. A persistent next nonce cannot silently move back.
- Shared existing `budgets` ledger enforces reserved plus actual gas against
  network/global limits, including flash-loan spending in the same database.
  Budget dates use the app timezone (default Africa/Lagos), not a competing UTC
  ledger. Pending reservations survive midnight. Journal timezone changes require
  explicit migration. P&L also records its UTC date and local budget date.
- `risk.py`: explicit approved capital, max trade, max loss, daily limits and a
  disabled-by-default release policy. Limits cannot raise the configured $0.10
  transaction, $1 network/day or $1 global/day ceilings, or lower existing tighter
  settings. $0.25 net minimum and $0.10 safety remain intact. Capital and deployment
  approvals default to zero; research sizes never grant funding permission.
- Two-party EIP-191 one-trade approval binds exact candidate JSON, deployment and
  complete risk-policy hashes, one nonce, fee/gas ceilings, expiry, cancellation
  permission and a unique consumed approval ID. Signatures must recover the funder
  and configured separate reviewer. Address separation and signatures do not prove
  that a human performed an independent security audit; that review is still an
  external prerequisite. An altered route, amount, policy or deployment invalidates
  the signatures. Recovery renewal requires new signatures for the same intent.
- `lifecycle.py`: offline dedicated signer integration, complete fresh validation
  before signing, durable signed bytes before sending, exact signed-envelope and
  sender verification, canonicality, pending-state simulation, native reserve,
  nonce, oracle, gas, pause, identity, allowance and deadline guards. On-chain trade
  deadline cannot exceed approval expiry. Merchant share must match configuration.
- Signed raw bytes stay in the existing mode-0600 SQLite store; status reports never
  expose them. The signer is not loaded by workers/discovery and cannot choose an
  arbitrary value transfer, recipient or calldata. A local execution transport is
  restricted to loopback Anvil with an explicit chain/client/node identity check.
- Ambiguous send, pending, dropped, replacement and cancellation paths retain
  reservations until a known canonical outcome. A known pending hash is recognized
  without simulating its already-used intent twice. Unknown nonce consumption
  quarantines and halts. Fee replacements keep nonce and trade calldata; they need
  fresh economics, the original minimum profit and authorized fee ceilings.
  Cancellation is zero-value to the operator, separately permitted, freshly fee
  estimated and risk-reserved. Both original/replacement hashes remain auditable.
- Crash recovery does not sign a second intent or release principal because a
  receipt is missing. Unsigned abandonment requires verified unchanged latest and
  pending nonces and no signed attempts. Expired signed trades require reconciliation
  or separately authorized cancellation, not blind resubmission.
- Emergency stop defaults on and is persistent. The CLI cannot silently clear a
  safety halt. Late reorgs reopen old reservations even alongside a newer nonce,
  remove provisional/final P&L and halt further signing. Reorg holds are not lost
  to a unique active-lane constraint.

`accounting.py` verifies the known transaction hash/sender/recipient, canonical
receipt block, confirmations, receipt-block executor code hash, exact own-executor
event identity and principal, customer/merchant split and ERC20 funding/payout
transfer deltas. It accounts for reverted and cancelled gas as well as success,
uses actual receipt gas/effective price and applicable existing L1/operator fee
logic, and rereads canonicality after accounting. Missing or invalid data halts
without releasing holds. A finalized over-reservation cost is recorded and halts.

Principal/customer/merchant token units and native fees are exact receipt quantities.
USD P&L is explicitly an **oracle valuation at the canonical receipt block**, with
point and conservative uncertainty-adjusted estimates. It is not a USD cash sale.
The merchant is already deducted from customer profit; slippage/safety allowances
are not charged again as fictitious realized fees. Positive trades cannot replenish
daily gas budgets. Finalized daily/cumulative P&L retains intent and transaction IDs.

No software oracle allowance guarantees a hard future USD exchange rate. Native
fee ceilings and conservative USD reservations are enforced; adverse valuation
changes are reported and stop further execution. OP/Base's total L1/operator hard
fee cap remains unproven, so the production execution guard rejects those chains.
Configured private submission also blocks until an own-capital private submission
path is independently reviewed; there is no silent public fallback.

## Deployment and protocols

`deployment.py` and `own-capital-deployment-check.py` prepare unsigned creation,
configuration and bounded zero-reset/revocable approval transactions. They pin the
compiled artifact SHA256, encode explicit distinct roles and agreed merchant bps,
compare exact deployed codehash plus executable bytes with only compiler-declared
immutables masked, restrict caps/routers, and leave the executor paused. Immutable
role getters must also match; runtime hash alone is insufficient. Optional creation
gas estimation is two read requests, persistently quota-counted, never a deployment.

Native funding calculations separate deployment gas, trading fees, reserve and
principal. No deployment USD cost or wallet funding amount is invented before real
roles, balances, chain fee model and current estimates are available. Allowance
plans are explicit and bounded, include zero-reset, and can be revoked. Do not
use an unlimited approval or fund the executor with a treasury to hide losses.

Aerodrome classic Base is implemented as **own-capital kind 3**, with unchanged
six-field Hop ABI. `fee=0/1` selects volatile/stable, not a V3 fee tier. Canonical
Base router/default factory are pinned at registration and execution; arbitrary
Solidly factories, chains and Slipstream remain unsupported. Python verifies real
pool identity, membership, pause, stable selector and reserves, and uses the exact
four-field route quote ABI. See [adapter review](AERODROME_ADAPTER_REVIEW.md).

Adding Aerodrome changes the Base pool-task ordering (96 tasks for the current
four-token catalog); old offset reports from `6e81404` must not be treated as the
same windows. Arbitrum's existing catalog remains 84 tasks. Start a new Base scan at
offset zero after updating, or use each new report's own `next_pool_offset`.

Camelot V2/V3/V4, Velodrome, LFJ and Curve remain assessed and blocked where deployed
ABI/execution verification is insufficient. Do not infer compatibility from an
exchange name or reuse a standard router ABI. See the
[protocol assessment](CAMELOT_AND_PROTOCOL_READINESS.md). No placeholder is enabled.

## Evidence and gas investigation

Requested offset-20 scan, run on `6e81404` before the catalog addition:

| Chain | Block | Samples | Requests | Best gross USDC | Optimistic net USD bound before actual gas |
| --- | ---: | ---: | ---: | ---: | ---: |
| Base | 71581284 | 16 | 110 | -0.917479 | -1.06353255 |
| Arbitrum | 534137647 | 16 | 78 | -0.012419 | -0.11668968 |

Total **188/360 requests**, 32 samples, no positive gross quote, no promising
candidate and no executor simulation. These bounds include merchant share,
slippage, oracle uncertainty and safety; real gas would lower them further. Exact
executable all-cost net is unavailable because simulation would not clear even the
gross-profit guard. See [exact scan evidence](evidence/own-capital-offset20-2026-12-17.json).

Local fork results, using sanitized read-only upstream proxies and 200-item caps:

- Avalanche block 103376429: administrative deployment/readiness passed, **45 reads**.
  Paused constructor/roles/runtime, restricted allowlists/caps, bounded approvals,
  emergency controls and revocation exercised with fork-only synthetic funding.
  [Evidence](evidence/own-capital-deployment-fork-2026-12-17.json).
- Base block 71662726: actual Aerodrome quote/swap ABI, pool liquidity and losing
  executor rollback passed, **11 reads** in the final cached-block run. The first
  run timed out at 83 reads; an 8-read retry revealed a harness assumption that
  Forge's deterministic test address had zero USDC. The fix records the preexisting
  balance and asserts exact deltas; capital checks were not weakened. Genuine
  router swaps matched fresh quotes; an unprofitable executor round trip reverted
  with principal, treasury, intents and allowances intact. No market prices were
  manufactured. [Evidence](evidence/aerodrome-fork-check-confirmed-2026-12-17.json).

Gas baseline supplied by the operator: receipt **343879**, estimate **432049**,
deployment **1513359**, at Avalanche block 103269555. No reduction is claimed.
Removing balance-delta checks, preserving unlimited router allowances or dropping
merchant/treasury checks would weaken invariants and was rejected. Branch-selector
and loop micro-optimizations have not demonstrated comparable historical savings.
Aerodrome adds code and can increase deployment/execution overhead. Forge whole-test
gas and synthetic router results are not a matched mainnet-protocol benchmark.
The exact original positive route fixture is required to reproduce the supplied
baseline; aggregate output/gas numbers alone do not identify it. The existing
bounded local replay command remains available once that local report is supplied.

Final automated checks: **287 Python tests passed**, **49 Solidity tests passed**
(including two intentionally gated fork harnesses in the ordinary offline run),
and the two actual upstream-backed fork checks above passed separately. Solidity
treasury fuzz cases ran 256 iterations per relevant test. Ruff and whitespace
checks passed. Two existing dependency deprecation warnings remain. Synthetic
positive fixtures, signatures and receipts are not counted as market opportunities.

Review regressions cover reorg holds beside a newer nonce, independent-connection
reservation races, local/UTC midnight budget boundaries, manipulated signer bytes,
late authority expiry during RPC, accepted-but-ambiguous pending submissions,
approval renewal, failed transaction costs and canonical payout verification.

## Exact local operator commands

Run in WSL on the development machine, not on the production VPS. Do not copy
production signer files into the laboratory. Preserve existing work before pulling.

```sh
cd ~/Arbitrary
git status --short --branch
git pull --ff-only origin codex/own-capital-lab-20261216
npm run contracts:test
.venv/bin/pytest -q
.venv/bin/ruff check .
git diff --check

# Read-only observation with caps across the entire invocation.
.venv/bin/python scripts/own-capital-lab.py discover \
  --chains 8453 42161 --pool-offset 0 --pool-checks 6 --routes 2 --refine 0 \
  --rpc-limit 180 --total-rpc-limit 360

# Actual isolated forks; no mainnet writes. Each run has its own 200-read cap.
.venv/bin/python scripts/own-capital-fork-check.py --rpc-limit 200
.venv/bin/python scripts/aerodrome-fork-check.py --rpc-limit 200

# Local journal state and emergency stop, not production-worker controls.
.venv/bin/python scripts/own-capital-control.py status
.venv/bin/python scripts/own-capital-control.py stop
.venv/bin/python scripts/own-capital-control.py reconcile \
  --chain 42161 --rpc-limit 80 --max-intents 2
```

Offline deployment plan (all JSON files require real reviewed public addresses;
none with placeholder addresses is shipped):

```sh
read -r -p 'Reviewed deployment configuration JSON: ' DEPLOY_CONFIG
ARTIFACT=contracts/out/OwnCapitalExecutor.sol/OwnCapitalExecutor.json
ARTIFACT_SHA=$(sha256sum "$ARTIFACT" | cut -d' ' -f1)
.venv/bin/python scripts/own-capital-deployment-check.py \
  --config "$DEPLOY_CONFIG" --artifact "$ARTIFACT" --artifact-sha256 "$ARTIFACT_SHA"
```

Deployment config fields: `chain_id`, `funder`, `operator`, `merchant`,
`merchant_fee_bps`; optional already verified `executor`, `max_principal_raw`,
`tokens[{address,cap_raw,approval_raw}]`, `routers[{address,kind}]`. Intermediate
token principal caps can be zero. A creation-only estimate additionally uses
`--estimate --rpc-env NAME_OF_CONFIGURED_RPC_ENV --gas-ceiling 3000000`; this reads
the private environment and does not print an endpoint or submit the plan. The
creation gas ceiling is not an approved deployment budget.

Signed approval files and risk configuration are private operator artifacts. A
`CapitalRisk` JSON requires chain, operator, funder, asset, reviewer and review
document SHA256; approved principal/trade limits default to zero, release disabled
and all review attestations false. Do not flip them to bypass unfinished reviews.
The exact schema is `CapitalRisk.model_json_schema()` in `own_capital/risk.py`.

```sh
read -r -p 'Verified deployment manifest JSON: ' DEPLOYMENT
read -r -p 'Reviewed risk JSON: ' RISK
read -r -p 'Exact candidate JSON (route and amount_in_raw): ' CANDIDATE

# Default is fresh unsigned validation, even though the script name says execute.
.venv/bin/python scripts/own-capital-execute-one.py \
  --risk "$RISK" --deployment "$DEPLOYMENT" --candidate "$CANDIDATE" --rpc-limit 300

# Offline proposal: enter a separately verified unused nonce and current fee bounds.
read -r -p 'Unused dedicated operator nonce: ' NONCE
read -r -p 'Approved gas limit: ' MAX_GAS
read -r -p 'Approved max fee per gas in wei: ' MAX_FEE
read -r -p 'Approved priority fee per gas in wei: ' PRIORITY
.venv/bin/python scripts/own-capital-control.py proposal \
  --risk "$RISK" --deployment "$DEPLOYMENT" --candidate "$CANDIDATE" \
  --nonce "$NONCE" --max-gas "$MAX_GAS" --max-fee "$MAX_FEE" --max-priority "$PRIORITY"

# Verify independently supplied signatures; this does not enable or reserve anything.
read -r -p 'Approval JSON with approval and signatures fields: ' APPROVAL
.venv/bin/python scripts/own-capital-control.py verify-approval \
  --risk "$RISK" --deployment "$DEPLOYMENT" --candidate "$CANDIDATE" --approval "$APPROVAL"
```

## Mandatory future one-transaction checklist

1. Obtain an independent contract, adapter, signer and journal security review of
   this exact revision/artifact. Record the real review document digest and trusted
   reviewer identity. Review ERC20 upgrades/bridge/transfer behavior and operational
   controls; local mocks and this coding review do not replace independent review.
2. Find a fresh genuinely economically eligible candidate. Current bounded quotes
   are negative. Require the full real-state executor simulation and fee estimate,
   not synthetic fork profit or an optimistic quote bound. Resolve chain fee-cap
   blockers; OP/Base execution remains rejected in this release.
3. Under separate explicit approval, deploy the reviewed own-capital artifact,
   paused. Verify exact deployed runtime and constructor getters; restrict tokens,
   router kinds and caps. Verify administrator and emergency ownership procedures.
   Keep flash-loan executor addresses separate. No mainnet deployment exists in
   this task's evidence.
4. Separately approve and fund dedicated limited-balance wallets on the exact
   chain, with real USDC principal and native gas reserve. Estimate deployment plus
   configuration/approval costs. Keep $0.10/transaction, $1/network/day and $1/global/day
   limits, and bounded revocable allowances. Do not infer L2 gas from Ethereum ETH.
5. Use one authoritative shared local ledger/config timezone, protected files,
   exclusive dedicated signer and a reconciled nonce. Review backups and recovery.
   Do not delete/change databases or move to a fresh data directory to reset budgets.
   A hostile host or administrator with keys/database control is outside this
   software's protection boundary.
6. Verify the deployed contract is safely configured and approve unpause as a
   separate administrative action. Record a reviewed enabled risk policy, then have
   the funder and independent reviewer authorize the exact candidate/deployment/
   risk hashes, unused nonce, fee ceilings, cancellation permission and expiry.
7. Only after all previous conditions and explicit new user authorization, a
   future operator may invoke the one-shot CLI with `--execute --release-reviewed`,
   an interactive dedicated mode-0600 keystore, and that approval. The additional
   `--resume-authorized-intent` flag can clear the *initial disabled-default* stop,
   never a safety/accounting/operator halt. These flags were not invoked here.
8. Reconcile the canonical outcome before any next approval. Missing/dropped data
   keeps reservations. Cancellation/replacement and renewed recovery authority are
   explicit `OwnExecution` APIs, never automatic loops or raw nonce resets. A safety
   halt needs separately reviewed recovery; the command cannot silently clear it.
   Save intent/attempt IDs, receipts, actual gas, payouts and oracle-valued P&L.

The scanner funding gate remains closed without those external prerequisites.
No production release, funding approval, signer unlock or execution authorization
was issued by this task. A profitable trade has still not been demonstrated.

After every checklist condition and a **new explicit authorization**, the exact
future one-shot invocation is below. It was not run during this development task:

```sh
read -r -p 'Dedicated reviewed mode-0600 keystore path: ' KEYSTORE
.venv/bin/python scripts/own-capital-execute-one.py \
  --risk "$RISK" --deployment "$DEPLOYMENT" --candidate "$CANDIDATE" \
  --approval "$APPROVAL" --keystore "$KEYSTORE" --rpc-limit 500 \
  --execute --release-reviewed --resume-authorized-intent
```

Do not invoke it with the current negative quotes, absent deployment/funding or
uncompleted review attestations. It intentionally fails those gates. Approval and
deadline expiry after slow RPCs are checked again immediately before dispatch.
