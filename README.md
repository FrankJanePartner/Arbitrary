# Arbitrary

Python and Solidity flash-loan arbitrage system under active development.

**Status: implementation in progress; not ready for live funds.** See [build status](docs/BUILD_STATUS.md).

See the [10 December readiness audit and bounded recheck commands](docs/READINESS_2026-12-10.md)
for current per-chain blockers, native balances, worker liveness and RPC quota findings.
The [Polygon oracle and broader route-search follow-up](docs/POLYGON_ORACLE_SEARCH_2026-12-10.md)
records feed validity, reporting fixes and the bounded 48-route result.

[Feed-specific freshness and valuation](docs/FEED_FRESHNESS_2026-12-11.md) documents the
reviewed per-feed policy, conservative USD handling and [operator-only VPS update/rollback](docs/VPS_ORACLE_UPDATE.md).

## Code

- [`contracts/src`](contracts/src): flash-loan executor and typed exchange adapters
- [`src/flasharb`](src/flasharb): configuration, market analysis, execution and storage
- [`tests`](tests) and [`contracts/test`](contracts/test): automated checks
- [`config/chains`](config/chains): Ethereum, Arbitrum, Base, Optimism, Polygon and Avalanche

## Local developer checks

Requires Python 3.12+, uv and Node.js/npm.

```sh
uv sync --locked
npm ci
uv run pytest -q
npm run contracts:build
npm run contracts:test
```

## Open the local dashboard

```sh
uv run flasharb init
uv run flasharb serve
```

Open http://127.0.0.1:8000 on the same computer. All networks start disabled. See [local operations and current limits](docs/LOCAL_OPERATIONS.md) before enabling a network.

## Commercial wallets

Customer profits, operator gas funds and merchant revenue have separate addresses. Merchant fees are explicit, default to 5% (500 basis points) and are immutable per deployed executor. See [wallet and fee configuration](docs/COMMERCIAL_WALLETS.md).

## Project guides

- [MVP specification and implementation plan](docs/MVP_IMPLEMENTATION_PLAN.md)
- [Execution checklist](docs/EXECUTION_CHECKLIST.md)
- [Integration evidence](docs/INTEGRATION_MATRIX.md)
- [Bounded own-capital research and funding blockers](docs/OWN_CAPITAL_EXPANSION_2026-12-17.md)
- [Own-capital lifecycle, deployment and one-transaction checklist](docs/OWN_CAPITAL_LIFECYCLE_2026-12-17.md)

No private keys or RPC secrets belong in this repository. No profitability guarantee or independent security audit is claimed.

For the office computer, follow [desktop setup](docs/DESKTOP_SETUP.md) and copy the [environment template](.env.example).
