# Local operation and current limits

Status: development checkpoint, not approved for funded operation. The six network registries exist; none has passed full fork certification. Base and OP Mainnet live execution is explicitly blocked pending a defensible L1/operator fee ceiling. Do not create a fake PASS evidence file to bypass a gate.

## Install and open the dashboard

From the repository root, with Python 3.12+, uv and Node/npm installed:

```sh
uv sync --locked
npm ci
npm run contracts:build
uv run flasharb init
uv run flasharb serve
```

Choose a dashboard password of at least 12 characters at the local prompt. Open http://127.0.0.1:8000 on the same computer. The server listens only on loopback. It starts in observe mode and cannot enable live signing through a browser. Do not expose it to the public internet. Stop with Ctrl+C; starting again preserves an emergency pause.

All networks start disabled. To observe Arbitrum, set an HTTPS RPC endpoint as `RPC_42161` in the repository-root `.env` file, then run:

```sh
uv run flasharb doctor --chain 42161
uv run flasharb enable 42161
uv run flasharb serve
```

RPC environment names are `RPC_1`, `RPC_42161`, `RPC_8453`, `RPC_10`, `RPC_137` and `RPC_43114`. Supply your actual endpoint locally; do not commit credentials. The repository-root `.env` is automatically loaded and ignored by Git. Existing process environment variables take precedence; restart the app after editing the file. Public wallet addresses and RPC endpoints share this file; signing keys stay in an encrypted keystore. See [desktop setup](DESKTOP_SETUP.md). A dashboard without configured RPC endpoints still opens and displays disconnected networks.

Use **one worker process at a time**. `serve`, `observe`, `simulate` and `run` each start a worker; an OS lock prevents duplicates. To monitor a separate CLI worker, use `uv run flasharb serve --dashboard-only`. RPC quotas persist across restarts; provider account-level quotas also apply.

## Controls and reports

```sh
uv run flasharb status
uv run flasharb pause
uv run flasharb resume
uv run flasharb observe --once
uv run flasharb report --out data/report.json
uv run flasharb report --format csv --out data/report.csv
uv run flasharb report --since 2026-12-01 --until 2026-12-07 --out data/weekly-report.json
uv run flasharb backup data/backup.db
```

The dashboard provides network toggles, policy limits, pause/resume, observations, transactions and exports. Observations are quotes, not earnings. Reports distinguish provisional receipts from finalized results; USD values use stored submission-time price snapshots. Emergency pause stops new trading attempts while continuing receipt reconciliation. Already-broadcast transactions cannot be undone by pausing.

## Deployment preparation

`flasharb deploy-plan` creates unsigned deployment payloads; `configure-plan` creates owner configuration payloads; `estimate-cost` estimates fees; `verify-deployment` checks runtime bytecode and roles. Run `uv run flasharb <command> --help` for their arguments. Owner, operator and payout recipient are separate roles. Existing external wallets supply addresses; this application does not invent a wallet or embed a recipient private key.

To prepare one unsigned contract deployment plan per configured network, use `uv run flasharb deploy-plans --out-dir data/deploy-plans`. The command writes one `deploy-plan-<chain ID>.json` per network and never broadcasts. Estimate the available plans with `uv run flasharb estimate-plans --plans-dir data/deploy-plans`. The report estimates each chain separately and never broadcasts. These plans do not include the later token/router configuration transactions. Base and OP Mainnet remain blocked for funded deployment while the L1/operator fee ceiling is unresolved; their fee figures are labeled estimates, not hard spending caps.

`apply-plan` can spend gas after a local encrypted-keystore unlock and explicit confirmation. Its fee figures are estimates, particularly on OP-stack chains; this command is not certified for deployment yet. Do not use it for funded deployment until the remaining checklist gates are resolved. No keys or funding are needed to inspect the code, run unit tests or open the disconnected dashboard.

The live worker starts only through the explicit `flasharb run --live --keystore PATH` command, an interactive start confirmation, and a local signer matching the configured operator. It verifies the current chain registry before scanning and checks the deployed executor, roles, token settings, router allowlists and pause state before considering a live transaction. The initial live-trial gas ceilings are enforced in code: at most $0.10 per transaction, $1 per network per day and $1 globally per day. Failed or reverted transactions still consume gas. This is not an independent security audit or a profitability guarantee. Keep the computer and RPC connection running; stop live submissions with `flasharb pause` or Ctrl+C. To watch it in the dashboard, use `flasharb serve --dashboard-only` in a second terminal so it does not start a competing worker.

Live scans use the conservative defaults in `config/app.yaml`: a four-minute interval, up to six routes and two loan-size samples per route, further limited by a per-scan RPC budget. Routes rotate across scans, and consecutive swaps on one DEX are batched into one sizing quote where the router supports it. These settings reduce RPC exhaustion but make coverage slower; they do not provide a low-latency MEV searcher or guarantee profitable trades. You can adjust `live_poll_seconds`, `live_max_route_quotes`, and `live_size_samples` after checking the provider allowance. The dashboard's minimum net profit and safety buffer are configurable. `min_profit_usd` is evaluated after estimated flash-loan premium, merchant share, gas, slippage allowance and safety buffer. Router quotes already include DEX trading fees and price impact.

Worker events are written to `data/logs/worker.jsonl` with five rotated backups and printed to the terminal. SQLite stores compact daily event and rejection-reason counters for 180 days, so date-filtered `flasharb report` summaries outlive detailed log rotation. Report dates are UTC. These records reflect actual worker events and do not generate synthetic scan progress; finalized profit is based on reconciled receipts, while observation counts and estimated opportunities are not earnings.

## Local data and recovery

The `data/` directory contains the SQLite database, dashboard password hash, reports and transaction/deployment journals. Keep it private and back it up. Never delete the database to clear a stuck transaction: pending nonces and budget reservations are financial state. Stop the worker before restoring a backup, retain the latest database, and reconcile against the chain before any new signing. Backup preservation of pause and pending fee reservations is tested. A restored database must still be reconciled against current on-chain nonces.

No licence has been added that grants public reuse rights. Repository access and source possession do not by themselves settle ownership or employment agreements; personal/company handover remains a separate documented step.


## Interrupted transactions and deployments

`uv run flasharb recover INTENT_ID` reconciles receipts and can resend the same signed bytes if the intent has not expired. Stop the worker first. Expired intents require explicit cancellation (`--cancel --keystore PATH`) or investigation; cancellations consume gas and remain budgeted. Private submission configuration has no public fallback. Never erase a pending record to bypass a reservation.

`apply-plan` uses plan-keyed records in the SQLite database. Repeat the exact same command to resume; confirmed steps are checked on-chain and skipped, while unresolved steps reuse the original signed nonce. A provisional/pending result means resume later, not create a new plan. Another unresolved owner plan prevents signing a different plan. Base/OP application remains blocked pending fee certification.

## Commercial deployments

Read [commercial wallet terms](COMMERCIAL_WALLETS.md). Regenerate all deployment plans for the new merchant-aware constructor. Use a separate data directory, operator key, customer recipient and budget for every installation. An address alone is not a wallet backup: keep signer recovery material under the customer's control.

Docker/Compose observer packaging is supplied. Docker is unavailable in the build environment, so the image has not been build-tested. Local Python/WSL installation is the verified path. Windows host sleep pauses polling; after waking, pending receipts are reconciled before scanning. Mainnet readiness still requires the acceptance gates in BUILD_STATUS.md.
