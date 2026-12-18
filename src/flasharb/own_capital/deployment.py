"""Offline, unsigned preparation. No signer, broadcaster or trust-registry mutation."""
import hashlib
import json
from pathlib import Path

from eth_abi import encode
from web3 import Web3

from .validation import Deployment, artifact_matches


def address(value):
    if not isinstance(value, str) or not Web3.is_address(value) or int(value, 16) <= 0xFFFF:
        raise ValueError("explicit non-placeholder address required")
    return Web3.to_checksum_address(value)


def integer(value, maximum, name, minimum=0):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"invalid {name}")
    return value


def load_artifact(path, expected_sha256):
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError("artifact sha256 mismatch")
    artifact = json.loads(raw)
    constructor = [x for x in artifact["abi"] if x.get("type") == "constructor"]
    if len(constructor) != 1 or [x["type"] for x in constructor[0]["inputs"]] != [
            "address", "address", "address", "uint16"]:
        raise ValueError("executor constructor mismatch")
    for key in ("bytecode", "deployedBytecode"):
        code = artifact[key]
        if code.get("linkReferences") or not bytes.fromhex(code["object"].removeprefix("0x")):
            raise ValueError("empty or unlinked artifact")
    runtime = artifact["deployedBytecode"]["object"]
    if not artifact_matches(runtime, artifact):
        raise ValueError("invalid runtime immutable mask")
    return artifact, digest


def unsigned(sender, target, signature, types, values):
    data = Web3.keccak(text=signature)[:4] + encode(types, values)
    return {"from": address(sender), "to": address(target), "value": "0x0",
            "data": "0x" + data.hex()}


def cost_and_funding(gas_units, max_fee_per_gas, native_balance, reserve_wei,
                     principal_raw, token_balance_raw):
    values = [gas_units, max_fee_per_gas, native_balance, reserve_wei,
              principal_raw, token_balance_raw]
    for value in values:
        integer(value, 2**256 - 1, "funding value")
    cost = gas_units * max_fee_per_gas
    return {"execution_gas_ceiling_wei": str(cost),
            "additional_chain_fees_included": False,
            "native_shortfall_wei": str(max(0, cost + reserve_wei - native_balance)),
            "token_shortfall_raw": str(max(0, principal_raw - token_balance_raw))}


def prepare(config, artifact):
    """Require explicit roles, limits and configuration; leave executor paused."""
    chain = integer(config["chain_id"], 2**63 - 1, "chain", 1)
    funder, operator, merchant = [address(config[x]) for x in ("funder", "operator", "merchant")]
    bps = integer(config["merchant_fee_bps"], 1000, "merchant bps")
    # Distinct roles are a stricter preparation policy than the Solidity constructor.
    if len({funder, operator, merchant}) != 3:
        raise ValueError("deployment preparation requires distinct roles")
    data = bytes.fromhex(artifact["bytecode"]["object"].removeprefix("0x")) + encode(
        ["address", "address", "address", "uint16"], [funder, operator, merchant, bps])
    deploy = {"from": funder, "value": "0x0", "data": "0x" + data.hex(), "chainId": chain}
    result = {"broadcast": False, "signed": False, "live_ready": False,
              "constructor_paused": True, "deployment_transaction": deploy,
              "admin_transactions": [], "approval_transactions": [],
              "blockers": ["local_fork_deployment_and_role_checks_required",
                           "runtime_and_immutable_getters_must_be_verified",
                           "independent_contract_and_adapter_security_review_required",
                           "no_trust_metadata_created", "explicit_live_approval_required"]}
    # An executor address is optional only for a creation-only offline plan.
    if "executor" not in config:
        if config.get("tokens") or config.get("routers"):
            raise ValueError("explicit executor required for configuration plans")
        return result
    executor = address(config["executor"])
    if executor in (funder, operator, merchant):
        raise ValueError("executor collides with role")
    result["admin_transactions"].append(unsigned(funder, executor, "setPaused(bool)", ["bool"], [True]))
    seen = set()
    for token in config["tokens"]:
        target = address(token["address"])
        if target in seen:
            raise ValueError("duplicate token")
        seen.add(target)
        cap = integer(token["cap_raw"], config["max_principal_raw"], "token cap")
        approved = integer(token["approval_raw"], cap, "approval")
        integer(config["max_principal_raw"], 2**128 - 1, "principal ceiling", 1)
        result["admin_transactions"].append(unsigned(funder, executor,
            "setToken(address,bool,uint256)", ["address", "bool", "uint256"], [target, True, cap]))
        # Explicit zero-reset supports tokens requiring approve(0) first.
        for amount in (0, approved):
            result["approval_transactions"].append(unsigned(funder, target,
                "approve(address,uint256)", ["address", "uint256"], [executor, amount]))
    seen = set()
    for router in config["routers"]:
        target = address(router["address"])
        if target in seen:
            raise ValueError("duplicate router")
        seen.add(target)
        kind = integer(router["kind"], 3, "router kind")
        if kind == 3:
            from .market import validate_aerodrome,AERO_FACTORY
            validate_aerodrome(chain,target,AERO_FACTORY)
        result["admin_transactions"].append(unsigned(funder, executor,
            "setRouter(address,uint8,bool)", ["address", "uint8", "bool"], [target, kind, True]))
    for tx in result["admin_transactions"] + result["approval_transactions"]:
        tx["chainId"] = chain
    return result


def verify_runtime(code, artifact, deployment: Deployment):
    """Immutable mask is necessary but roles must additionally be read on chain."""
    return artifact_matches(code, artifact) and (
        Web3.keccak(hexstr=code).hex().removeprefix("0x").lower()
        == deployment.codehash.removeprefix("0x").lower())


async def estimate_creation(plan, rpc, gas_ceiling):
    integer(gas_ceiling, 30_000_000, "gas ceiling", 21_000)
    tx = plan["deployment_transaction"]
    if rpc.chain_id != tx["chainId"]:
        raise ValueError("RPC chain mismatch")
    rpc.session_call_limit = 2
    await rpc.check_chain(force=True)
    call = {k:v for k,v in tx.items() if k != "chainId"}
    estimate = int(await rpc.call("eth_estimateGas", [{**call, "gas": hex(gas_ceiling)}]), 16)
    if not 21_000 <= estimate <= gas_ceiling:
        raise ValueError("creation estimate exceeds ceiling")
    return estimate
