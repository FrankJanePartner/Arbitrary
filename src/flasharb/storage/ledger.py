import csv
import json
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path


def report_rows(store, since=None, until=None):
    result = []
    for r in store.rows(
        "SELECT id,chain_id,tx_hash,status,metadata,receipt,created FROM executions ORDER BY created DESC"
    ):
        created = datetime.strptime(r["created"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        ).date()
        if since and created < date.fromisoformat(str(since)):
            continue
        if until and created > date.fromisoformat(str(until)):
            continue
        meta = json.loads(r.pop("metadata") or "{}")
        receipt = json.loads(r.pop("receipt") or "{}")
        r.update(
            {
                "asset": meta.get("asset"),
                "recipient": meta.get("recipient"),
                "merchant": meta.get("merchant"),
                "merchant_fee_bps": meta.get("merchant_fee_bps", 0),
            }
        )
        r.update(receipt.get("accounting", {}))
        result.append(r)
    return result


def summary(store, since=None, until=None):
    rows = report_rows(store, since, until)
    final = [r for r in rows if r.get("finalized")]
    return {
        "trades": len(rows),
        "finalized": len(final),
        "pending": len(store.pending()),
        "gas_usd": str(sum((Decimal(r["gas_usd"]) for r in final), Decimal(0))),
        "merchant_fee_usd": str(
            sum((Decimal(r.get("merchant_fee_usd", "0")) for r in final), Decimal(0))
        ),
        "net_usd": str(sum((Decimal(r["net_usd"]) for r in final), Decimal(0))),
        "reserved_usd": str(store.reserved()),
        "period": {
            "since_utc": str(since) if since else None,
            "until_utc": str(until) if until else None,
            "trade_window": "submission record created date; pending includes all unresolved submissions",
        },
        "valuation_basis": "submission price snapshots; infrastructure costs excluded",
    }


def activity_summary(store, since=None, until=None):
    """Summarize genuine persisted daily scan counters and route rejections."""
    logs = store.path.parent / "logs"
    counts = Counter()
    rejections = Counter()
    networks = {}
    first = last = None
    clauses, args = [], []
    if since:
        clauses.append("day_utc>=?")
        args.append(str(since))
    if until:
        clauses.append("day_utc<=?")
        args.append(str(until))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    daily_rows = store.rows(
        "SELECT day_utc,chain_id,event,reason,count,first_at,last_at FROM activity_daily"
        + where
        + " ORDER BY day_utc,chain_id,event,reason",
        tuple(args),
    )
    for row in daily_rows:
        first = min(first, row["first_at"]) if first else row["first_at"]
        last = max(last, row["last_at"]) if last else row["last_at"]
        network = str(row["chain_id"])
        event = row["event"]
        if row["reason"]:
            rejections[row["reason"]] += row["count"]
        else:
            counts[event] += row["count"]
            by_event = networks.setdefault(network, Counter())
            by_event[event] += row["count"]
    # Older versions wrote structured files but did not persist daily counters.
    # Use the retained logs only when the new durable counter table is empty.
    if not daily_rows:
        for path in sorted(logs.glob("worker.jsonl*")):
            try:
                with path.open(encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            row = json.loads(line)
                            timestamp = row.get("timestamp")
                            event = row.get("event")
                            if not timestamp or not event:
                                continue
                            day = timestamp[:10]
                            if (since and day < str(since)) or (until and day > str(until)):
                                continue
                            counts[event] += 1
                            first = min(first, timestamp) if first else timestamp
                            last = max(last, timestamp) if last else timestamp
                            if event == "opportunity_rejected":
                                rejections.update(str(x) for x in row.get("reasons", []))
                            network = row.get("chain_id")
                            if network is not None:
                                networks.setdefault(str(network), Counter())[event] += 1
                        except (ValueError, TypeError):
                            continue
            except OSError:
                continue
    obs_clauses, obs_args = [], []
    if since:
        obs_clauses.append("date(created)>=?")
        obs_args.append(str(since))
    if until:
        obs_clauses.append("date(created)<=?")
        obs_args.append(str(until))
    obs_where = " WHERE " + " AND ".join(obs_clauses) if obs_clauses else ""
    observation_rows = store.rows(
        "SELECT chain_id,payload FROM observations" + obs_where, tuple(obs_args)
    )
    observed_by_chain = Counter()
    for row in observation_rows:
        observed_by_chain[str(row["chain_id"])] += 1
    return {
        "first_event": first,
        "last_event": last,
        "event_counts": dict(counts),
        "rejection_reasons": dict(rejections),
        "event_counts_by_chain": {
            network: dict(counter) for network, counter in sorted(networks.items())
        },
        "stored_observations_by_chain": dict(observed_by_chain),
        "period_utc": {"since": str(since) if since else None, "until": str(until) if until else None},
        "source": "durable UTC daily worker counters and persisted observations",
        "counter_retention_days": 180,
    }


def export_report(store, path, format="json", since=None, until=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = report_rows(store, since, until)
    if format == "json":
        path.write_text(
            json.dumps(
                {
                    "summary": summary(store, since, until),
                    "activity": activity_summary(store, since, until),
                    "executions": rows,
                },
                indent=2,
            )
        )
    elif format == "csv":
        keys = sorted({k for r in rows for k in r} or {"id", "chain_id", "status"})
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    else:
        raise ValueError("unsupported report format")
    return path
