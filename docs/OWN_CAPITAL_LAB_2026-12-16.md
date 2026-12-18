# Own-capital laboratory — 16 December 2026

The [17 December expansion](OWN_CAPITAL_EXPANSION_2026-12-17.md) adds a separate
reviewed market catalog, bounded multi-network observation and unsigned real-state
candidate validation. The original evidence below remains unchanged.

This branch extends the December 14 quote-evidence work. It is a local testing
laboratory, not a deployed or ready-to-run self-funded trading service. No secrets,
production data, deployed flash-loan executors or VPS processes were changed.

## Implemented

- Separate `OwnCapitalExecutor.sol`, initially paused. No Aave call or loan fee.
  The immutable funding wallet supplies an approved amount per trade. An owner-set
  per-asset cap bounds the principal; the operator cannot choose a payout address.
- Two/three swaps in one atomic call, approved tokens/routers, deadlines, per-hop
  output floors, replay prevention and a reentrancy phase guard. Each router's
  allowance is cleared. Standard non-rebasing ERC20s only; do not approve arbitrary
  tokens. No automatic native-coin wrapping, bridges or token conversion.
- Existing token balances cannot subsidize a loss. A successful trade must return
  principal plus at least the specified positive customer profit after merchant
  share. Both go to the funding wallet, making retained profit available for a
  subsequent trade. This does not schedule trades or guarantee USD net after gas.
- Merchant rate is explicitly configured at construction and capped at 10% like
  the existing executor; operator documentation must preserve the agreed 5% if
  applicable, not silently set it to zero. Initial wallet allocation is separate
  from the merchant/recipient configuration of the flash-loan executor.
- Python sizing helper considers minimum, geometric midpoint and upper amount,
  bounded by wallet balance minus reserved principal and a configured raw-token
  exposure cap. Native gas stays separate. This does not replace reconciliation.
- Own-capital economics reuses existing conservative fees/oracle/slippage/budget
  calculations with premium zero, requires strictly positive net even with floor
  zero, and never permits zero on-chain minimum profit. It expects a fee estimate
  for the actual own-capital contract; borrowing-contract gas must not be reused.
- `scripts/capital-balances.py` checks public wallet balances in the six supported
  registry networks. Up to eight HTTP attempts per selected chain, no retries.
  Every chain's reads are pinned to one block. Configured loan-token decimals are
  checked on-chain. Provider messages are not echoed (they may contain credentials).
  The local RPC counters/cooldowns may be updated; no modes, balances, approvals,
  enabled networks or execution journals are altered. No balance means no capital
  allocation; a native coin balance is gas, not automatically a USDC position.

## First laptop commands (WSL Ubuntu, not VPS)

Preserve existing work. First inspect `git status --short --branch`; do not force
checkout or stash unknown changes. Fetch this branch into a separate worktree:

```sh
cd ~/Arbitrary
git fetch origin codex/own-capital-lab-20261216
git worktree add ../Arbitrary-own-capital-lab --detach origin/codex/own-capital-lab-20261216
cd ../Arbitrary-own-capital-lab
uv sync --locked --python 3.12
```

For balance inspection only, invoke the checker from the original repo directory
so that the original config/.env and local quota database are used. It only reads
balances but may increment persistent RPC counters. Do not copy a keystore into
the lab and do not start another live worker:

```sh
cd ~/Arbitrary
../Arbitrary-own-capital-lab/.venv/bin/python \
  ../Arbitrary-own-capital-lab/scripts/capital-balances.py \
  --config ../Arbitrary-own-capital-lab/config/app.yaml --chains 1 137 43114 42161 8453 10
```

The checker loads the original current directory's .env privately, using the lab
checkout's pinned registry/config in the command above. It does not overwrite the
laptop configuration. If config loading fails, stop; do not bypass digests. Use `--wallet`
only with a public address to inspect a different/new wallet. BNB, Celo and zkSync
are not covered by this six-chain check. A missing URL is reported BLOCKED.

Do not count $29 distributed over chains as $29 usable in one transaction. Inspect
actual USDC and native gas balances first. No USD portfolio price is inferred.
Select one network, reserve deployment/configuration/approval and failed gas costs,
then agree an explicit principal amount and gas budget before any real transaction.
If there is too little remaining capital, continue free local/fork tests instead
of repeatedly paying deployment costs. No mainnet gas estimate has been made here.

## Remaining gates before live use

1. Independent contract review and adversarial token/adapter tests, including the
   intended V3 routes; no broad claim of audited security is made here.
2. Replay the suspicious historical routes and compare per-hop/batched quotes,
   actual pool liquidity and fork execution. Large-loss quote cause remains unknown.
3. Build deterministic artifact/ABI verification, configuration/deployment plan,
   actual executeOwn gas simulation, transaction intents and reconciliation for its
   event. The current flash-loan CLI must not be pointed at this new contract.
4. Separate wallet, capital reservations, pending/confirmed/reverted accounting,
   crash recovery, per-day gas-loss limits, withdrawals and deposit accounting.
5. No-signer current-market simulation before a small authorized live transaction.
   Even a successful trade can be a net loss after gas; compute reconciled earnings.
6. Only then implement a separate VPS service and restart/keystore procedure. No
   continuous self-funded worker or automatic compounding process exists yet.

## Local validation

Results are recorded below after execution. Synthetic unit tests are not market
profit evidence. The existing npm dependency advisories are not fixed by this lab.

Validation completed locally: 149 Python tests passed (11 new), 33 Solidity tests
passed (18 own-capital cases and 15 existing flash-loan cases), Ruff and
`git diff --check` passed. Both treasury-preservation fuzz tests ran 256 cases.
V3 adapter checks use mocks, not actual network pools. Two existing Python
deprecation warnings and a harmless missing Foundry signature-cache warning remain.
No RPC credentials were available or used, no historical fork replay/current market
probe occurred, and no mainnet deployment, approval, transfer or signing occurred.
These results establish tested local behavior, not profit or a security audit.

## Bounded real-market quote audit

The next check requires no capital or approvals. From the original laptop repo
(to use its .env and quota DB), after updating the lab checkout to this revision:

```sh
cd ~/Arbitrary
../Arbitrary-own-capital-lab/.venv/bin/python \
  ../Arbitrary-own-capital-lab/scripts/capital-quotes.py \
  --config ../Arbitrary-own-capital-lab/config/app.yaml \
  --chain 137 --amounts 1 2 5 --routes 4 --rpc-limit 160 \
  --out ../Arbitrary-own-capital-lab/data/capital-quotes-137.json
```

This validates the configured integration and token decimals, discovers the
configured pools and compares batched and detailed per-hop quotes at one numeric
block. At the end it checks that block's canonical hash did not change. There is
no automatic repeat on a reorg, rate limit or quota failure. Partial samples are
preserved, including a batched result when the detailed comparison later fails.
The request budget covers verification and discovery as well as quotes; it may
stop before all requested routes are complete. No swaps, funds, wallet approvals,
new executor deployment or mode/worker changes are involved. Requests count toward
the persistent local allowance and may consume shared provider credits.

The full JSON retains per-hop token-normalized amounts and raw route identities.
Matching outputs establishes agreement of these two quote methods, not independent
proof of market-price correctness or that liquidity is adequate. Loss cause can
still require reserve/tick inspection and actual fork execution. Quoted surplus
excludes gas, merchant share, slippage allowance, safety and oracle uncertainty.
It is not executable or realized profit. Start-token amounts are USDC units, not
a guaranteed USD valuation. Zero USDC holdings do not prevent this read-only check.

This helper adds 15 synthetic test cases for small-size precision, mixed token
units, mismatches, canonical-hash changes, request-budget handling and partial
sample retention. No real RPC endpoint was contacted in development.

## Follow-up: pool impact and search diversity

Operator evidence from December 16 shows 48 negative samples in the first two
Polygon windows. Both quote methods agree, but that is not an independent market
verification. The printed best/worst routes share the same first pool, and the scanner
orders routes by first-pool groups, concentrating early windows. One final
WETH/USDC pool returns only ~0.61 to ~0.87 USDC as its input WETH increases from
~0.000716 to ~0.003313; this suggests, but does not prove, severe price impact.
We must inspect actual state before attributing those losses to liquidity.

`pool-impact-audit.py` reads the retained block, verifies its canonical hash,
validates pool tokens/fee/factory and factory getPool, checks decimals, reads slot0
and active liquidity, and obtains a fresh single-hop quote at that historical block.
It calculates a token-normalized spot benchmark from sqrtPriceX96 independently of
the quote output, deducts nominal fee only from that benchmark and reports the
shortfall versus it. The benchmark is NOT an executable price or profit estimate.
Active liquidity's raw value is not USD depth; tick distribution and actual fork
execution remain necessary for complete execution analysis. No pool is blacklisted
or safety threshold relaxed from these diagnostics alone.

Maximum 48 HTTP attempts, no retries, no signing/approvals/transfers. Provider
archive restrictions may block the audit; do not bypass identity/hash checks or
blindly rerun quota failures. Results preserve completed hops on partial failure.

```sh
cd ~/Arbitrary
../Arbitrary-own-capital-lab/.venv/bin/python \
  ../Arbitrary-own-capital-lab/scripts/pool-impact-audit.py \
  --config ../Arbitrary-own-capital-lab/config/app.yaml \
  --report ../Arbitrary-own-capital-lab/data/capital-quotes-137-window2.json \
  --amount 5 --out ../Arbitrary-own-capital-lab/data/pool-impact-137.json
```

The quote auditor also gains an opt-in `--diverse-starts` flag, interleaving first
pool groups without losing/duplicating routes. It does not change the production
worker. Offsets under this alternate ordering are not disjoint with the earlier
original-order windows; restart at offset zero and report the ordering explicitly.
Summaries now identify the first pool and hop fee tiers so identically named token
paths are not confused. This improves sampling coverage, not expected returns.

After adding pool-impact diagnostics and optional search diversity, all 171 Python
tests passed, including 22 targeted quote/pool tests. Ruff and whitespace checks
passed. No Solidity source changed in this follow-up; the prior 33 Solidity tests
remain the latest contract run. No real RPC calls were made in development.

## Saved positive Avalanche quote: ephemeral executor replay

The operator's report at block 103269555 contains a quoted surplus of 0.001079
USDC at input 1 USDC, and 0.000751 USDC at input 2 USDC, on the V3 500 -> 3000
route. Input 5 USDC loses 0.008661 USDC. This is a positive quote, not earned net
profit. Larger principal does not monotonically improve surplus. Current policy
requires $0.25 net plus $0.10 safety, so those quotes cannot qualify under it even
with free gas. No threshold has been changed to make the result appear eligible.

`own-capital-replay.py` selects the largest saved positive quoted surplus, validates
the configured chain/allowlists and canonical saved block, then launches an
EPHEMERAL LOCAL ANVIL chain 31337. A quota-counted localhost proxy permits only
read methods to the real upstream RPC; mainnet send methods cannot pass this gate.
Anvil alone receives all synthetic deployment, configuration, funding, allowance
and execution transactions. No real wallet, signer key or keystore is used.
Temporary funding is transferred by impersonating the configured Aave aToken ON
THE LOCAL FORK ONLY; no new pools or prices are manufactured. This reduces the
local copy's Aave balance, not the real reserve and not the Uniswap pools.

The test uses a one-raw-unit customer-profit requirement and minimum hop outputs
of one solely to measure successful executor execution and gas. These deliberately
minimal LOCAL diagnostic thresholds do NOT apply the production USD/slippage
policy and must never become a live transaction template. The runner returns
`live_eligible:false` and `production_thresholds_applied:false` explicitly. It
checks that received customer surplus matches the saved quote after merchant fee.
It retains estimated gas, local receipt gas and local deployment gas. Capital
state, gas and protocol behavior can differ from a later real transaction.

After replay, an optional fee scenario combines historical quote/gas with current
fee and oracle snapshots using existing conservative economics. It is marked
`not_executable_due_to_snapshot_mix:true`; even an eligible mathematical scenario
cannot authorize trading. Oracle errors block the scenario, not silently relax
freshness. A fresh current route and full end-to-end simulation are still required.
Deployment/setup/approval costs and hosting are excluded from this per-trade
scenario; account-level profitability must include them separately.

Maximum 240 actual upstream HTTP attempts by default (including any fee/price
reads), one attempt per upstream request, no provider retries. Provider credits
and local daily quota are consumed. Startup/replay is time-bounded and the local
node is killed afterward. A failed canonical recheck marks the replay unverified.
Anvil stdout/stderr and raw provider errors are not printed; only fixed statuses
or exception types are retained. The child receives no RPC secrets in environment
or arguments, only the loopback gate URL.

With the existing local node packages and compiled OwnCapital artifact from the
successful contract tests, run from the original laptop repo:

```sh
cd ~/Arbitrary
../Arbitrary-own-capital-lab/.venv/bin/python \
  ../Arbitrary-own-capital-lab/scripts/own-capital-replay.py \
  --config ../Arbitrary-own-capital-lab/config/app.yaml \
  --report ../Arbitrary-own-capital-lab/data/capital-quotes-43114-diverse.json \
  --rpc-limit 240 \
  --out ../Arbitrary-own-capital-lab/data/own-capital-replay-43114.json
```

Development tests use a plain local Anvil with mock tokens/routers to test runner
success, gas capture, rollback on a losing route, candidate selection, and rejection
of historical mixed-snapshot economics as a live candidate. No real Avalanche
replay has been run by the assistant. Missing node packages/artifacts explicitly
skip the two local integration cases; prepare them with npm ci and contracts:test.
No self-funded live service, independent contract audit or profitable transaction
is asserted by these results.

Validation after adding the replay runner: 175 Python tests passed, with both new
local-node integration cases executed (no skips), Ruff and whitespace passed.
No contract source was changed; 33 Solidity tests remain the latest contract run.
The real candidate's historical execution and gas still await the operator run.
