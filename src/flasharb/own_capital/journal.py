"""Durable own-capital state, serialized across processes by SQLite BEGIN IMMEDIATE.

Raw signed bytes stay in the mode-0600 store; reports never expose them. No RPC or
signer is invoked by this module. Principal is not released on missing receipts.
"""
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo


TERMINAL = ("confirmed", "reverted", "cancelled", "aborted_unsigned")


def utc_day(timestamp=None):
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).date().isoformat()


class OwnJournal:
    def __init__(self, store, timezone="Africa/Lagos"):
        self.store = store
        self.timezone = timezone
        ZoneInfo(timezone)
        self.store.db.executescript("""
CREATE TABLE IF NOT EXISTS own_intents(
 id TEXT PRIMARY KEY, chain_id INTEGER NOT NULL, operator TEXT NOT NULL,
 funder TEXT NOT NULL,asset TEXT NOT NULL,nonce INTEGER NOT NULL,principal TEXT NOT NULL,
 gas_native TEXT NOT NULL,gas_usd TEXT NOT NULL,status TEXT NOT NULL,
 candidate TEXT NOT NULL,deployment TEXT NOT NULL,risk TEXT NOT NULL,approval TEXT NOT NULL,
 payload TEXT,metadata TEXT,receipt TEXT,pnl TEXT,created REAL NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS own_nonces(chain_id INTEGER,operator TEXT,next_nonce INTEGER,
 PRIMARY KEY(chain_id,operator));
CREATE TABLE IF NOT EXISTS own_attempts(hash TEXT PRIMARY KEY,intent_id TEXT NOT NULL,
 raw_tx TEXT NOT NULL,payload TEXT NOT NULL,kind TEXT NOT NULL,created REAL NOT NULL,
 FOREIGN KEY(intent_id) REFERENCES own_intents(id));
CREATE TABLE IF NOT EXISTS own_approvals(id TEXT PRIMARY KEY,digest TEXT NOT NULL,intent_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS own_audit(seq INTEGER PRIMARY KEY,intent_id TEXT,event TEXT,payload TEXT,created REAL);
""")
        with self.store.atomic():
            previous = self.store.get_state("own:budget_timezone")
            if previous is not None and previous != timezone:
                raise ValueError("budget timezone change requires explicit ledger migration")
            self.store.set_state("own:budget_timezone",timezone)
            # Quarantine holds may coexist with a newer lane after a late reorg.
            self.store.db.execute("DROP INDEX IF EXISTS own_active_lane")
            self.store.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS own_active_lane_v2
                ON own_intents(chain_id,operator) WHERE status NOT IN
                ('confirmed','reverted','cancelled','aborted_unsigned','reorged','quarantined','accounting_blocked')""")

    def day(self,timestamp=None):
        return datetime.fromtimestamp(time.time() if timestamp is None else timestamp,
                                      ZoneInfo(self.timezone)).date().isoformat()

    def row(self, id):
        rows = self.store.rows("SELECT * FROM own_intents WHERE id=?", (id,))
        return rows[0] if rows else None

    def event(self, id, event, payload=None):
        self.store.db.execute("INSERT INTO own_audit(intent_id,event,payload,created) VALUES(?,?,?,?)",
                              (id, event, json.dumps(payload or {}, default=str), time.time()))

    def halted(self):
        return self.store.get_state("own:emergency_stop", {"halted":True,"reason":"disabled_by_default"})["halted"]

    def stop(self, reason="operator_stop"):
        with self.store.atomic():
            self.store.set_state("own:emergency_stop", {"halted":True,"reason":reason})
            self.event(None, "emergency_stop", {"reason":reason})

    def resume(self, verified_authorization):
        # Only a service-verified signed approval may reach this method. CLI has no resume command.
        if not verified_authorization:
            raise ValueError("verified one-trade authorization required")
        with self.store.atomic():
            self.store.set_state("own:emergency_stop", {"halted":False,"reason":"explicit_authorization"})
            self.event(None,"resume",{"authorization_digest":verified_authorization})

    def active(self, chain_id=None):
        query = "SELECT * FROM own_intents WHERE status NOT IN ('confirmed','reverted','cancelled','aborted_unsigned')"
        return self.store.rows(query + (" AND chain_id=?" if chain_id else ""), (chain_id,) if chain_id else ())

    def reserve(self, id, risk, deployment, candidate, approval, approval_digest,
                nonce, gas_native, gas_usd, actual_balance):
        gas_usd = Decimal(gas_usd)
        if not gas_usd.is_finite() or not 0 < gas_usd <= risk.max_loss_usd:
            raise ValueError("maximum transaction loss exceeded")
        amount = int(candidate["amount_in_raw"])
        if not 0 < amount <= risk.max_trade_raw <= risk.approved_capital_raw or gas_native <= 0:
            raise ValueError("capital limits exceeded")
        with self.store.atomic():
            existing = self.row(id)
            if existing:
                if (existing["candidate"] != json.dumps(candidate,sort_keys=True)
                        or existing["approval"] != approval.model_dump_json()):
                    raise ValueError("intent identity collision")
                return existing
            if self.halted():
                raise ValueError("emergency stop active")
            if self.store.rows("SELECT id FROM own_approvals WHERE id=?", (approval.approval_id,)):
                raise ValueError("approval already consumed")
            if any(r["operator"].lower() == risk.operator.lower() for r in self.store.pending(risk.chain_id)):
                raise ValueError("legacy pending nonce blocks own-capital lane")
            pending = self.active(risk.chain_id)
            if any(r["operator"] == risk.operator.lower() for r in pending):
                raise ValueError("unresolved own-capital nonce lane")
            held = sum(int(r["principal"]) for r in pending
                       if r["funder"] == risk.funder.lower() and r["asset"] == risk.asset.lower())
            if held + amount > min(risk.approved_capital_raw, actual_balance):
                raise ValueError("principal already reserved or balance insufficient")
            lane = self.store.rows("SELECT next_nonce FROM own_nonces WHERE chain_id=? AND operator=?",
                                   (risk.chain_id,risk.operator.lower()))
            if lane and lane[0]["next_nonce"] > nonce:
                raise ValueError("persistent nonce ahead of network; reconcile")
            self.store.reserve("own:"+id,risk.chain_id,gas_usd,risk.network_daily_usd,
                               risk.global_daily_usd,self.day())
            now = time.time()
            self.store.db.execute("""INSERT INTO own_intents
                (id,chain_id,operator,funder,asset,nonce,principal,gas_native,gas_usd,status,
                 candidate,deployment,risk,approval,created,updated)
                 VALUES(?,?,?,?,?,?,?,?,?,'prepared',?,?,?,?,?,?)""",
                (id,risk.chain_id,risk.operator.lower(),risk.funder.lower(),risk.asset.lower(),nonce,
                 str(amount),str(gas_native),str(gas_usd),json.dumps(candidate,sort_keys=True),
                 deployment.model_dump_json(),risk.model_dump_json(),approval.model_dump_json(),now,now))
            self.store.db.execute("INSERT INTO own_nonces VALUES(?,?,?) ON CONFLICT(chain_id,operator) DO UPDATE SET next_nonce=excluded.next_nonce",
                                  (risk.chain_id,risk.operator.lower(),nonce+1))
            self.store.db.execute("INSERT INTO own_approvals VALUES(?,?,?)", (approval.approval_id,approval_digest,id))
            self.event(id,"reserved",{"principal_raw":str(amount),"gas_usd":str(gas_usd),"nonce":nonce})
            return self.row(id)

    def update(self,id,status,**fields):
        allowed = {"payload","metadata","receipt","pnl","gas_native","gas_usd"}
        if set(fields)-allowed:
            raise ValueError("unsupported journal update")
        values = {"status":status,"updated":time.time(),**fields}
        with self.store.atomic():
            self.store.db.execute("UPDATE own_intents SET "+",".join(k+"=?" for k in values)+" WHERE id=?",
                                  (*values.values(),id))
            self.event(id,status)

    def abort_unsigned(self,id,latest,pending):
        with self.store.atomic():
            row = self.row(id)
            if (not row or row["status"] != "prepared" or latest != pending or latest != row["nonce"]
                    or self.store.rows("SELECT hash FROM own_attempts WHERE intent_id=?",(id,))):
                raise ValueError("cannot release potentially signed or consumed nonce")
            self.store.settle("own:"+id,Decimal(0),self.day())
            self.store.db.execute("UPDATE own_nonces SET next_nonce=? WHERE chain_id=? AND operator=?",
                                  (latest,row["chain_id"],row["operator"]))
            self.update(id,"aborted_unsigned")

    def performance(self):
        cumulative, daily, trades = Decimal(0), {}, []
        for row in self.store.rows("SELECT id,status,pnl FROM own_intents WHERE pnl IS NOT NULL"):
            pnl = json.loads(row["pnl"])
            if not pnl.get("finalized") or row["status"] not in TERMINAL:
                continue
            net = Decimal(pnl["net_usd_conservative"])
            cumulative += net
            daily[pnl["day_utc"]] = str(Decimal(daily.get(pnl["day_utc"],"0"))+net)
            trades.append({"intent_id":row["id"],"status":row["status"],**pnl})
        return {"cumulative_net_usd_conservative":str(cumulative),"daily":daily,"trades":trades,
                "valuation_basis":"canonical receipt-block oracle; USD valuation is an estimate"}
