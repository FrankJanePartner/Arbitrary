# Operator-only VPS update and rollback

These are future manual instructions. The development task did not run them, access
the VPS, stop its live worker, unlock a signer, deploy or broadcast. Review the commit
and the [feed audit](FEED_FRESHNESS_2026-12-11.md) before scheduling maintenance.

Run commands in a persistent VPS terminal. Set the current checkout path by changing
into it first; no installation path or service unit is assumed. The snippets use Bash.

## 1. Stage and test without changing the running checkout

From the **existing** VPS repository:

```bash
set -euo pipefail
umask 077
ARBITRARY_REPO="$PWD"
ARBITRARY_OLD_SHA="$(git rev-parse HEAD)"
ARBITRARY_BRANCH=codex/feed-specific-oracle-freshness-20261211
test -z "$(git status --porcelain --untracked-files=normal)" || {
  echo 'Stop: preserve and review local source changes first.'; exit 1;
}
git fetch origin "$ARBITRARY_BRANCH"
ARBITRARY_NEW_SHA="$(git rev-parse FETCH_HEAD)"
printf 'Installed: %s\nCandidate: %s\n' "$ARBITRARY_OLD_SHA" "$ARBITRARY_NEW_SHA"
git log --oneline "$ARBITRARY_OLD_SHA..$ARBITRARY_NEW_SHA"
git diff --stat "$ARBITRARY_OLD_SHA" "$ARBITRARY_NEW_SHA"
ARBITRARY_STAGE="${ARBITRARY_REPO}-oracle-${ARBITRARY_NEW_SHA:0:12}"
git worktree add --detach "$ARBITRARY_STAGE" "$ARBITRARY_NEW_SHA"
(
  cd "$ARBITRARY_STAGE"
  uv sync --locked
  npm ci
  npm run contracts:test
  uv run pytest -q
  uv run ruff check src tests scripts
  uv run python - <<'PY'
from pathlib import Path
from flasharb.config import load_config
c = load_config(Path('config/app.yaml'))
assert c.policy.price_max_age == 300
for chain in c.chains:
    for token in chain.tokens:
        if token.loan or token.address.lower() == chain.native_token.lower():
            assert token.oracle_policy is not None
            print(chain.chain_id, token.symbol, token.oracle_policy.max_age_seconds)
PY
)
```

No `.env`, `data/`, keystore or production virtualenv is copied or modified by staging.
Do not run `serve`, `observe`, `simulate`, `run`, `apply-plan` or `recover` in the staged
checkout. Staging tests use mocks/local EVM fixtures, with no mainnet signing. Node.js,
npm and uv must already be installed. The contract test command builds the local
artifacts needed by Python integration tests; it does not deploy mainnet contracts.

Stop if the fetched candidate does not match the reviewed commit. Preserve the printed
installed SHA for rollback. Do not stash, reset or overwrite unknown local source edits.

## 2. Maintenance activation — only when the operator chooses to stop live execution

Continue in the same terminal after reviewing staging results. First pause and stop
the existing worker through its actual supervisor. There is no guessed service name:

```bash
cd "$ARBITRARY_REPO"
uv run flasharb pause
read -r -p 'Existing systemd unit (leave blank for a manually launched worker): ' ARBITRARY_UNIT
if [ -n "$ARBITRARY_UNIT" ]; then
  sudo systemctl stop "$ARBITRARY_UNIT"
else
  echo 'Stop the original worker with Ctrl+C in its own terminal, and disable any auto-restart supervisor.'
  read -r -p 'Press Enter after it has exited: ' ARBITRARY_ACK
fi
uv run flasharb status > /tmp/arbitrary-before-oracle-update.json
python3 - <<'PY'
import json
from pathlib import Path
s = json.loads(Path('/tmp/arbitrary-before-oracle-update.json').read_text())
assert not s['worker']['running'], 'Worker lock still held: do not switch source'
assert s['paused'], 'Pause was not persisted'
PY
mkdir -p data
printf '%s\n' "$ARBITRARY_OLD_SHA" > data/oracle-update-rollback-sha
uv run flasharb backup "data/pre-oracle-update-${ARBITRARY_OLD_SHA:0:12}.db"
git switch --detach "$ARBITRARY_NEW_SHA"
uv sync --locked
uv run python - <<'PY'
from pathlib import Path
from flasharb.config import load_config
c = load_config(Path('config/app.yaml'))
assert c.policy.price_max_age == 300
PY
uv run flasharb status
uv run flasharb oracle-status --chain 1
uv run flasharb oracle-status --chain 43114
```

Inspect all oracle ages, limits, sequencer and price-bound results. These two probes
cost at most 16 local-counted requests total; stop on quota/provider errors. Feed
compliance is not authorization to trade. Other networks can be checked individually
after reviewing allowance. `.env`, keystores, the database, pending nonces and stored
policy are preserved. The new worker must stay paused while being checked.

To restart reconciliation under an existing reviewed service, the operator may run
`sudo systemctl start "$ARBITRARY_UNIT"` if its existing launch command is still correct.
For a manually launched process, reuse the original approved command. If using the
standard CLI, an explicit foreground launch is:

```bash
read -r -p 'Path to the existing encrypted operator keystore: ' ARBITRARY_KEYSTORE
uv run flasharb run --live --keystore "$ARBITRARY_KEYSTORE"
```

This command prompts locally for confirmation and the keystore password. Do not paste
passwords or keys into shell commands. It starts a live-capable worker, so it is an
operator action outside this development task. Persisted pause must remain true.
Do not run a manual worker alongside a service. Resume trading only after a separate
operator decision, reconciliation, fresh simulation and budget checks. No `resume`
command is included in this update procedure.

## 3. Rollback source while preserving financial state

Keep pending transactions and the current database. **Do not restore the old database
just to roll back code**: that can lose signed intents, reservations or receipt history.

```bash
cd "$ARBITRARY_REPO"
uv run flasharb pause
if [ -n "${ARBITRARY_UNIT:-}" ]; then
  sudo systemctl stop "$ARBITRARY_UNIT"
else
  echo 'Stop the current worker in its terminal and disable auto-restart.'
  read -r -p 'Press Enter after it has exited: ' ARBITRARY_ACK
fi
uv run flasharb status > /tmp/arbitrary-before-oracle-rollback.json
python3 - <<'PY'
import json
from pathlib import Path
s = json.loads(Path('/tmp/arbitrary-before-oracle-rollback.json').read_text())
assert not s['worker']['running'], 'Worker lock still held'
assert s['paused'], 'Pause was not persisted'
PY
ARBITRARY_OLD_SHA="$(cat data/oracle-update-rollback-sha)"
uv run flasharb backup data/pre-oracle-rollback-current.db
git switch --detach "$ARBITRARY_OLD_SHA"
uv sync --locked
uv run flasharb status
```

Restart only the original reviewed supervisor/launch command, keeping pause true and
reconciling the preserved journal before another trading decision. The older code
reintroduces the 300-second false-stale behavior; rollback restores the old behavior,
not readiness. It also does not understand conservative upper-price budget metadata;
before resuming under old code, review all affected pending reservations and receipts.
Do not erase journals, release reservations manually, or broadcast a replacement to
work around an oracle rejection. The backup files are for separately reviewed disaster
recovery, not automatic code rollback.
