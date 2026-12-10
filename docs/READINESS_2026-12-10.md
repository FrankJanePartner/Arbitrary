# Readiness audit — 10 December 2026

**Live execution remains blocked. No genuine profitable opportunity was found in the bounded samples.**
Work continues in the existing architecture on `codex/readiness-safety-20261210`, from
`cfb4e6e`. The original working tree was clean. No contracts were deployed, secrets
changed, funds moved, live workers started, or mainnet transactions broadcast.

## Worker and RPC diagnosis

The stored mode is `live`, stored worker flag is `running`, and pause is false.
There was no live worker process. Persisted flags survive an abrupt process exit;
they are intent/history, not liveness. Status now probes the OS-owned worker lock:
effective mode is `stopped`, with `stored_mode: live` separately disclosed. No stored
operating mode or pause setting was changed by this work. A held lock proves ownership,
not worker responsiveness or trading readiness.

Historical SQLite counters repeatedly reached the local 10,000 HTTP-attempt cap on
chains 1, 137 and 43114. Their old health records contain only `RpcError`, dated
26 November; there is no `data/logs/worker.jsonl` in this checkout. Those records
cannot distinguish historical provider throttling, provider credit exhaustion,
transport failure and local quota exhaustion. Earlier provider daily-limit reports
are consistent with exhaustion, but the missing responses prevent a definitive
provider-side root cause attribution.

Current small sequential checks returned HTTP 200 and the correct IDs on the five
configured funded networks. No current throttling was reproduced. Arbitrum, OP and
Base are disabled in stored settings and have no stored worker health; “not connected”
was not proof that their RPCs were faulty. Base was intentionally excluded from funded
network probes.

There were 247 one-off audit HTTP attempts, sequential and bounded per network,
including the BNB/zkSync public-endpoint probes. These exploratory read-only clients
did not write the production usage counters. The new bounded Polygon fork (114
requests) and temporary-state Polygon simulation scan (93 requests) used the persistent
counter. Future `rpc-probe` and bounded helpers count their requests there. Local caps
are per chain and UTC day; **they do not measure or cap a provider's shared account
credits, compute-unit weights, other applications, or Forge's old direct-runner usage**.

## Seven funded networks

Balances below are native gas at the **configured operator wallet**, independently
queried by chain ID. They are snapshots, not proof of balances at other wallets or a
recommendation to transfer funds. No wallet addresses or credential-bearing endpoints
are included. For 56 and 324, the existing chain-specific gas-wallet environment value
or the global gas-wallet value was used, without editing configuration.

| Network / ID | In runtime code | RPC/ID | Native gas balance | Executor | Flash loan / available USDC | DEX route evidence | Fee model | Current blockers |
|---|---|---|---|---|---|---|---|---|
| Ethereum / 1 | Yes | Configured endpoint, ID verified | 0.008283182393710996 ETH | Runtime, roles, pause and permissions PASS at 26599147 | Aave V3, 5 bps; 513,886,347.895165 USDC | 5 discovered V2/V3 pools; 20 closed routes; sampled 100 USDC returned 99.950784 | EIP-1559, reserved gas limit × max fee | No net-profitable candidate; fresh price/gas/executor simulation and trial caps still required |
| Arbitrum One / 42161 | Yes | Configured endpoint, ID verified | **0 ETH** | Not configured | Aave V3, 5 bps; 25,835,480.860941 USDC | 5 pools; 20 routes; sample returned 99.740914 USDC | Arbitrum estimate includes L1 posting gas | Operator has no gas; executor missing; sampled route loses money |
| OP Mainnet / 10 | Yes | Configured endpoint, ID verified | **0 ETH** | Not configured | Aave V3, 5 bps; 2,317,168.253528 USDC | 5 pools; 20 routes; sample returned 31.352596 USDC | Execution + buffered L1/operator estimates | Live execution blocked by existing hard fee-bound gate; no operator gas/executor; sample loses money |
| Polygon PoS / 137 | Yes | Configured endpoint, ID verified | 45.517111194604008026 POL | Runtime, roles, pause and permissions PASS at 98794934 | Aave V3, 5 bps; 11,842,623.005424 USDC | 15 pools; 290 routes; initial sample returned 56.972838 USDC; later bounded scan rejected both selected routes | EIP-1559 gas reservation | No profitable candidate; fresh strict simulations/cost/nonce/pause checks required before any trade |
| Avalanche C-Chain / 43114 | Yes | Configured endpoint, ID verified | 0.5466908341701774 AVAX | Runtime, roles, pause and permissions PASS at 102749044 | Aave V3, 5 bps; 15,066,332.660396 USDC | 5 pools; 20 routes; sample returned 50.319877 USDC | EIP-1559 gas reservation | No profitable candidate; fresh strict checks and trial caps required |
| BNB Smart Chain / 56 | **No** | Official public endpoint, ID verified; no `RPC_56` configured | 0.007108207451284628 BNB | No integration configured or verified | Aave V3 pool/provider match; flash-enabled USDC reserve; 5 bps; 3,087,093.349964916363230888 USDC | Official V3 factory/router/quoter have code; USDC/WBNB 500/3000 pools have nonzero active liquidity | Not implemented/certified here | Runtime registry, feeds, fee path and execution/fork tests absent; USDC has **18 decimals**, current USDC sizing/fixtures assume six-decimal magnitudes |
| zkSync Era / 324 | **No** | Official public endpoint, ID verified; no `RPC_324` configured | **0 ETH** | No integration configured or verified | Aave V3 pool/provider match; flash-enabled USDC reserve; 5 bps; 49,603.511371 USDC | Official V3 factory/router/quoter have code; USDC/WETH 500/3000 pools have nonzero active liquidity | No verified pubdata/deployment/transaction fee path here | No operator gas, registry, compatible deployment/runtime proof, fee certification or execution/fork tests |

The five configured-market route/liquidity snapshots were pinned to blocks 26599147,
532014462, 160649599, 98794934 and 102749044 respectively. The BNB/zkSync Aave checks
were at 138512986 / 73320577; their later DEX checks were at 138514184 / 73320638.
Pool counts are discovery results, not liquidity quality guarantees. Sample outputs
are one route each, not an exhaustive search or evidence that every route loses money.
Gas balances were checked before these deeper probes, using the latest balance.

Base (8453) remains one of the six configured chains, with no executor configured and
an OP fee model. It is outside the user's funded list; no balance or readiness inferred.

## BNB and zkSync verification

No runtime chain files or placeholder addresses were added. Protocol deployments
exist, but a funding balance and compatible-looking interfaces do not certify an
executor. BNB needs decimal-aware loan policy/fixtures, verified feeds, fee handling,
and real-protocol execution tests before a registry can safely be enabled. zkSync
needs deployment/runtime verification and fee/pubdata handling appropriate to its
active execution environment; the existing Ethereum solc artifact, type-2 signer,
and `evm` fee enum do not establish that compatibility.

Sources checked on 10 December 2026:

- [Aave official deployment list](https://aave.com/help/aave-101/accessing-aave),
  [official address reference](https://aave.com/docs/reference/addresses),
  [BNB address book](https://github.com/bgd-labs/aave-address-book/blob/main/src/AaveV3BNB.sol),
  [zkSync address book](https://github.com/bgd-labs/aave-address-book/blob/main/src/AaveV3ZkSync.sol).
- [Uniswap BNB V3 deployments](https://developers.uniswap.org/docs/protocols/v3/deployments/v3-bnb-deployments)
  and [zkSync V3 deployments](https://developers.uniswap.org/docs/protocols/v3/deployments/v3-zksync-deployments).
- [BNB official endpoint/chain ID](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/)
  and [zkSync network details](https://docs.zksync.io/zksync-network/zksync-era/network-details).
- [zkSync fee structure](https://docs.zksync.io/zksync-protocol/era-vm/transactions/fee-model/fee-structure)
  and [transaction lifecycle](https://docs.zksync.io/zksync-protocol/era-vm/transactions/transaction-lifecycle).
- [Arbitrum estimation](https://docs.arbitrum.io/arbitrum-essentials/how-to-estimate-gas)
  and [OP predeploy fee specification](https://specs.optimism.io/protocol/predeploys.html).

## Economics and atomic enforcement

The existing `Policy.min_profit_usd` is configurable. The added CLI changes only that
floor, validates the live trial caps, and pauses new trades. No production floor was
changed during this task. Defaults remain $0.25 minimum net and $0.10 safety buffer.

Router quotes include swap fees and price impact. The profitability calculation
subtracts the rounded-up Aave premium, merchant share, maximum gas liability,
applicable fee-model components, compounded per-hop slippage allowance and safety
buffer, then compares against the configured net-profit floor. Default merchant share
is 5%, verified against each configured deployed executor. No cost was removed to
manufacture eligibility. The existing merchant gross-up is conservative in addition
to the contract's customer-profit check.

The Solidity callback verifies the pool/initiator/context, preserves preexisting
treasury balances, checks repayment plus premium, checks customer profit **after**
merchant deduction, approves repayment, pays out, and verifies the retained repayment
balance. Aave pulls repayment before `execute` completes. Any failed repayment,
minimum-profit check, swap or payout reverts the whole transaction. Gas on a mainnet
revert still costs money; the contract cannot atomically enforce USD gas profitability.

The $0.10 gas/transaction, $1/network/day and $1/global/day live caps remain in place.
Pending liabilities remain reserved; simulation, refresh, deadlines, slippage, pause,
signer/nonce checks and receipt/reorg reconciliation remain enabled. OP-stack funded
execution stays blocked because buffered L1/operator estimates are not certified hard
fee ceilings. No gas or profit floor was relaxed.

## Implemented observability and request controls

- CLI/dashboard distinguish stopped worker from stored mode; timestamps and network
  results are explicitly historical. No activity or opportunities are synthesized.
- Last successful head, scan metrics, quote outputs and rejection reason survive
  later failures and are available even without a console reporter.
- Status shows current UTC local request allowance separately from historical health.
- Known domain failures have fixed safe reason codes; arbitrary exception text and
  nonnumeric provider error codes cannot echo secrets.
- Provider daily/monthly quota exhaustion gets no immediate retries and a persisted
  cooldown of at least an hour, or longer valid `Retry-After`. Provider reset time is
  unknown; an hour is a retry delay, not an assertion that credits reset hourly.
- Short throttles retain bounded retries/backoff; long Retry-After returns promptly
  to the worker with cooldown. Generic repeated failures also back off per chain.
- Same-block contract reads are cached, bounded to 512 entries and invalidated when
  the observed head hash changes; `latest` reads, simulations and fresh heads are
  never cached. Registry/deployment verification reuse cached chain checks and the
  scan block rather than fetching duplicate head/ID calls.
- `rpc-probe` requires one configured chain and uses at most three HTTP attempts,
  with no retries. Wrong-chain detection prevents balance reads on the wrong chain.
- `bounded-fork.py` enforces a cumulative request cap, no retries, persisted quota
  accounting and an upstream read-method allowlist; Forge receives only a loopback
  endpoint. The older direct fork runner has no such cumulative bound.

## Verification evidence

- Baseline: 82 Python tests passed. Final suite: **100 passed**, with two dependency
  deprecation warnings. Ruff and `git diff --check` passed. Regression coverage was
  added and run failing before the corresponding fixes.
- Fresh read-only review found a concurrent-client cooldown overwrite. A two-client
  regression reproduced it; cooldown writes now atomically retain the longest deadline
  and any active provider quota classification.
- Solidity artifact build passed; runtime bytecode unchanged. All 15 Solidity tests
  passed, including 256 randomized treasury-preservation cases.
- [Polygon bounded protocol fork](evidence/bounded-fork-137-20261210.json): all four
  V3 and mixed V2/V3 repayment/payout and atomic-revert tests passed at block 98795224,
  using 114 of 200 allowed requests. **Synthetic market; no real profit evidence.**
- [Polygon isolated simulation scan](evidence/simulation-137-20261210.json): 93 requests,
  block 98795331, 15 pools, two routes and four quotes. Both selected routes failed to
  cover loan principal plus premium. No eligible candidate reached executor simulation;
  this is a successful scan, **not** an executor-simulation PASS.
- The five other configured network protocol forks and combined worker fork acceptance
  runs were not repeated in this task, to conserve provider quotas. Previous dated
  evidence remains historical. BNB/zkSync execution is untested and blocked.

## Exact local commands

Run in the existing WSL checkout. These commands do not start live trading:

```sh
cd /home/jpartner/Arbitrary
git branch --show-current
git status --short
.venv/bin/flasharb status
pgrep -af '[f]lasharb run --live' || true
```

Use **one** RPC probe at a time; inspect its result and provider dashboard allowance
before choosing the next chain. Each costs at most three requests and never scans routes:

```sh
.venv/bin/flasharb rpc-probe --chain 137
# Other configured funded IDs, individually: 1, 42161, 10, 43114
```

Deeper deployment checks are read-only but cost more calls. Choose one of 137, 1 or
43114; stop on quota/health errors. Arbitrum/OP currently lack configured executors:

```sh
.venv/bin/flasharb verify-deployment 137
# Optional broader registry check on this chain only:
.venv/bin/flasharb doctor --chain 137
```

Bounded, isolated simulation scan (no signer, no live-worker start, no operating-state
changes; uses the existing persistent request quota). It considers at most two routes
with two size samples. `SCAN_COMPLETED` does not mean a candidate passed simulation:

```sh
.venv/bin/python scripts/simulate-chain.py --chain 137 --rpc-limit 120 --out data/simulation-137.json
```

Local unit and Solidity checks, then an optional bounded protocol fork:

```sh
.venv/bin/pytest -q
.venv/bin/ruff check src tests scripts/bounded-fork.py scripts/simulate-chain.py
npm run contracts:build
npm run contracts:test
.venv/bin/python scripts/bounded-fork.py --chain 137 --rpc-limit 200 --out data/fork-137.json
```

Only if you choose to change the production minimum-profit preference, this command
sets $0.05 and pauses new trades; it retains the gas caps and other policy fields:

```sh
.venv/bin/flasharb set-min-profit 0.05
```

BNB and zkSync intentionally reject the configured-chain commands. They need a tested
integration before they can be selected; do not copy their public audit endpoints or
addresses into the trusted registry and call them ready.

Before any real transaction: confirm the intended operator wallet on each chain,
resolve zero gas/missing executor/fee-model blockers, obtain a fresh genuinely positive
net candidate, and pass fresh executor simulations and all trial spending gates.
Review provider allowance and required private submission configuration. Then the
operator must explicitly authorize live execution and unlock the local signer through
the existing CLI confirmation flow. Deployment, gas transfers and live activation need
separate explicit instructions. No live-start or broadcast command was run here.
