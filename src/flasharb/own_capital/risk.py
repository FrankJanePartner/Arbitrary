"""Explicit single-trade authority. No keys or authorizations are shipped."""
import hashlib
import json
import time
from decimal import Decimal

from eth_account import Account
from eth_account.messages import encode_defunct
from pydantic import Field, field_validator, model_validator
from web3 import Web3

from ..models import Model


def digest(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class CapitalRisk(Model):
    chain_id: int = Field(gt=0)
    operator: str
    funder: str
    asset: str
    approved_capital_raw: int = Field(default=0, ge=0)
    max_trade_raw: int = Field(default=0, ge=0)
    max_loss_usd: Decimal = Field(default=Decimal("0.10"), gt=0, le=Decimal("0.10"))
    network_daily_usd: Decimal = Field(default=Decimal("1"), gt=0, le=1)
    global_daily_usd: Decimal = Field(default=Decimal("1"), gt=0, le=1)
    independent_reviewer: str
    security_review_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    enabled: bool = False
    dedicated_wallet_reviewed: bool = False
    token_behavior_reviewed: bool = False
    independent_security_reviewed: bool = False
    fee_hard_cap_reviewed: bool = False

    @field_validator("operator", "funder", "asset", "independent_reviewer")
    @classmethod
    def address(cls, value):
        if not Web3.is_address(value) or int(value, 16) == 0:
            raise ValueError("invalid risk address")
        return Web3.to_checksum_address(value)

    @model_validator(mode="after")
    def limits(self):
        if self.max_trade_raw > self.approved_capital_raw:
            raise ValueError("trade cap exceeds approved capital")
        if self.independent_reviewer.lower() in {self.operator.lower(), self.funder.lower()}:
            raise ValueError("independent reviewer must be separate")
        return self


class OneTradeApproval(Model):
    approval_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    risk_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    deployment_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidate_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    nonce: int = Field(ge=0)
    expires_at: int = Field(gt=0)
    max_gas: int = Field(gt=0)
    max_fee_per_gas: int = Field(gt=0)
    max_priority_fee: int = Field(ge=0)
    allow_cancel: bool = False

    def message(self):
        return encode_defunct(text="Arbitrary OwnCapital one trade v1\n" +
                             json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")))


def verify_approval(approval, signatures, risk, deployment, candidate, now=None):
    now = int(time.time()) if now is None else now
    if approval.expires_at <= now or approval.expires_at > now + 3600:
        raise ValueError("approval expired or exceeds one hour")
    if (approval.risk_digest != digest(risk)
            or approval.deployment_digest != digest(deployment)
            or approval.candidate_digest != digest(candidate)):
        raise ValueError("approval context mismatch")
    try:
        recovered = {Account.recover_message(approval.message(), signature=s).lower()
                     for s in signatures}
    except Exception:
        raise ValueError("invalid approval signature") from None
    if recovered != {risk.funder.lower(), risk.independent_reviewer.lower()}:
        raise ValueError("funder and independent reviewer signatures required")
    if (risk.chain_id != deployment.chain_id or risk.operator.lower() != deployment.operator.lower()
            or risk.funder.lower() != deployment.funder.lower()):
        raise ValueError("risk deployment identity mismatch")
    amount = int(candidate["amount_in_raw"])
    if (not 0 < amount <= risk.max_trade_raw <= risk.approved_capital_raw
            or amount > deployment.approved_principal_raw
            or candidate["route"]["chain_id"] != risk.chain_id
            or candidate["route"]["hops"][0]["token_in"].lower() != risk.asset.lower()):
        raise ValueError("principal outside approved limits")
    return digest(approval)
