# Imported pytest fixtures intentionally share their injected argument names.
# ruff: noqa: F811
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from threading import Barrier

import pytest

from flasharb.own_capital import accounting, journal as journal_module
from flasharb.own_capital.accounting import reconcile_own
from flasharb.own_capital.journal import OwnJournal
from flasharb.own_capital.lifecycle import intent_id
from flasharb.own_capital.risk import digest
from flasharb.storage.db import Store
from test_own_capital_lifecycle import setup, activate, receipt, price_fixture  # noqa: F401


@pytest.mark.asyncio
async def test_old_receipt_reorg_restores_hold_with_newer_nonce_active(setup, monkeypatch):
    s = setup
    activate(s)
    first = await s.engine.execute(s.candidate, s.approval, s.signatures())
    old_id = first["intent_id"]
    s.rpc.receipts[first["tx_hash"]] = receipt(s, old_id)
    s.rpc.head_block["number"] = "0x65"
    monkeypatch.setattr(accounting, "prices", price_fixture)
    await reconcile_own(s.journal, s.chain, s.rpc)
    assert s.journal.row(old_id)["status"] == "confirmed"
    assert s.store.reserved() == 0

    s.rpc.latest = s.rpc.pending = 1
    approval = s.approval.model_copy(update={"approval_id": "e" * 64, "nonce": 1})
    new_id = await s.engine.prepare(s.candidate, approval, s.signatures(approval))
    assert s.journal.row(new_id)["status"] == "prepared"
    new_hold = s.store.reserved()
    s.rpc.reorg = True
    await reconcile_own(s.journal, s.chain, s.rpc)

    assert s.journal.row(old_id)["status"] == "reorged"
    assert s.journal.row(new_id)["status"] == "prepared"
    assert s.journal.halted()
    assert s.store.reserved() == new_hold + Decimal("0.05")
    assert {r["id"] for r in s.journal.active()} == {old_id, new_id}
    assert not s.journal.performance()["trades"]


def test_settled_legacy_spending_counts_at_lagos_midnight(setup, monkeypatch):
    s = setup
    activate(s)
    # UTC still December 17; the shared Africa/Lagos ledger is already December 18.
    now = datetime(2026, 12, 17, 23, 30, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(journal_module.time, "time", lambda: now)
    s.store.reserve("legacy-midnight", s.chain.chain_id, Decimal("0.98"),
                    Decimal(1), Decimal(1), "2026-12-18")
    s.store.settle("legacy-midnight", Decimal("0.98"), "2026-12-18")
    with pytest.raises(ValueError, match="budget"):
        s.journal.reserve(intent_id(s.approval), s.risk, s.deployment, s.candidate,
                          s.approval, digest(s.approval), 0, 1, Decimal("0.05"), 2_000_000)
    assert not s.journal.active()
    assert s.store.reserved() == 0


def test_two_connections_racing_for_nonce_reserve_once(setup):
    s = setup
    activate(s)
    barrier = Barrier(2)

    def reserve(letter):
        store = Store(s.store.path)
        try:
            journal = OwnJournal(store)
            approval = s.approval.model_copy(update={"approval_id": letter * 64})
            barrier.wait(timeout=10)
            try:
                journal.reserve(intent_id(approval), s.risk, s.deployment, s.candidate,
                                approval, digest(approval), 0, 1, Decimal("0.05"), 2_000_000)
                return True
            except (ValueError, sqlite3.IntegrityError) as error:
                # SQLite's uniqueness failure is also a safe refusal, not a second hold.
                return type(error).__name__
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(reserve, ("d", "e")))
    assert outcomes.count(True) == 1
    assert len(s.journal.active()) == 1
    assert s.store.reserved() == Decimal("0.05")
    assert len(s.store.rows("SELECT * FROM own_approvals")) == 1


@pytest.mark.asyncio
async def test_signer_changed_gas_never_persists_or_broadcasts(setup):
    s = setup
    activate(s)

    class ChangedEnvelope:
        address = s.operator.address

        def sign_transaction(self, tx):
            return s.operator.sign_transaction({**tx, "gas": tx["gas"] + 1})

    s.engine.signer = ChangedEnvelope()
    with pytest.raises(ValueError, match="envelope"):
        await s.engine.execute(s.candidate, s.approval, s.signatures())
    assert not s.rpc.sent
    assert not s.store.rows("SELECT * FROM own_attempts")
    assert s.journal.row(intent_id(s.approval))["status"] == "prepared"
    assert s.store.reserved() == Decimal("0.05")


@pytest.mark.asyncio
async def test_recovery_renewal_requires_two_signatures_and_preserves_raw(setup):
    s = setup
    activate(s)
    s.rpc.send_error = True
    first = await s.engine.execute(s.candidate, s.approval, s.signatures())
    renewed = s.approval.model_copy(update={"expires_at": s.approval.expires_at + 30})
    with pytest.raises(ValueError, match="signatures"):
        s.engine.renew_recovery_authority(first["intent_id"], renewed, s.signatures(renewed)[:1])
    assert s.journal.row(first["intent_id"])["approval"] == s.approval.model_dump_json()
    s.engine.renew_recovery_authority(first["intent_id"], renewed, s.signatures(renewed))
    assert json.loads(s.journal.row(first["intent_id"])["approval"])["expires_at"] == renewed.expires_at
    s.rpc.send_error = False
    await s.engine.rebroadcast(first["intent_id"], renewed, s.signatures(renewed))
    assert s.rpc.sent[0] == s.rpc.sent[1]
    assert len(s.store.rows("SELECT * FROM own_attempts")) == 1
    assert s.store.reserved() == Decimal("0.05")
