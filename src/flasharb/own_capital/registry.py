"""Reviewed research markets, separate from production's integrity manifest."""
import hashlib
import json
from pathlib import Path

from web3 import Web3

from ..models import Token, Venue


def laboratory_chain(chain, directory=Path("config/lab")):
    raw = (directory / "markets.json").read_bytes()
    lock = json.loads((directory / "registry.lock.json").read_text())
    if hashlib.sha256(raw).hexdigest() != lock["sha256"]:
        raise ValueError("laboratory registry integrity mismatch")
    entry = json.loads(raw)["chains"][str(chain.chain_id)]
    result = chain.model_copy(deep=True)
    known = {t.address.lower() for t in result.tokens}
    for record in entry["tokens"]:
        if record["address"].lower() in known:
            continue
        if not record["sources"] or record.get("behavior") != "standard_review_required":
            raise ValueError("unreviewed token")
        result.tokens.append(Token(address=Web3.to_checksum_address(record["address"]),
                                   symbol=record["symbol"], decimals=record["decimals"]))
        known.add(record["address"].lower())
    routers = {v.router.lower() for v in result.venues}
    for record in entry["venues"]:
        if not record["sources"] or record["kind"] not in (0, 1, 2, 3):
            raise ValueError("unsupported laboratory adapter")
        if record["kind"] == 3:
            from .market import validate_aerodrome
            validate_aerodrome(chain.chain_id, record["router"], record["factory"])
        if record["router"].lower() in routers:
            continue
        fields = {k: v for k, v in record.items() if k != "sources"}
        for field in ("router", "factory", "quoter"):
            if fields.get(field):
                fields[field] = Web3.to_checksum_address(fields[field])
        result.venues.append(Venue(**fields))
        routers.add(record["router"].lower())
    # These additions are research candidates, never a production enable signal.
    result.enabled = False
    result.executor = None
    return result
