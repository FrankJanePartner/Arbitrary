"""Read native gas and configured loan-token balances; never sign or send."""
import argparse
import asyncio
import json
from decimal import Decimal, localcontext
from pathlib import Path

from dotenv import load_dotenv
from web3 import Web3

from flasharb.config import load_config
from flasharb.market.rpc import from_config


def units(amount, decimals):
    with localcontext() as ctx:
        ctx.prec = 100
        return str(Decimal(amount) / Decimal(10)**decimals)


async def inspect_chain(chain, config, wallet=None):
    address = wallet or chain.operator
    row = {"chain_id": chain.chain_id, "network": chain.name, "broadcast": False}
    if not address or not Web3.is_address(address) or int(address, 16) == 0:
        return row | {"status": "BLOCKED", "reason": "public_wallet_missing_or_invalid"}
    address = Web3.to_checksum_address(address)
    row["wallet"] = address
    rpc = None
    try:
        rpc = from_config(chain, config)
        rpc.max_attempts = 1
        rpc.session_call_limit = 8
        await rpc.check_chain()
        # Pin the portfolio snapshot within this chain to one block.
        block = int(await rpc.call("eth_blockNumber", []), 16)
        row["block"] = block
        native = int(await rpc.call("eth_getBalance", [address, hex(block)]), 16)
        row["native_gas"] = {"symbol": chain.native_symbol, "amount": units(native, 18)}
        row["trading_tokens"] = []
        for token in chain.tokens:
            if not token.loan:
                continue
            (decimals,) = await rpc.contract_call(token.address, "decimals()", [], [],
                                                   ["uint8"], block)
            if decimals != token.decimals:
                raise ValueError("token decimals mismatch")
            (balance,) = await rpc.contract_call(token.address, "balanceOf(address)",
                                                ["address"], [address], ["uint256"], block)
            row["trading_tokens"].append({"symbol": token.symbol, "address": token.address,
                "decimals": token.decimals, "raw_balance": str(balance),
                "amount": units(balance, token.decimals)})
        row["status"] = "BALANCES_READ"
        row["own_capital_ready"] = False
        row["note"] = "Balances only: no executor, allowance, gas budget or profitable route verified"
    except Exception as error:
        # Provider strings can contain credentials. Do not print them.
        row.update(status="BLOCKED", reason=type(error).__name__)
    finally:
        if rpc:
            row["rpc_usage"] = rpc.usage_snapshot()
            await rpc.close()
    return row


async def main(args):
    # Use the current operator directory's env even when trusted registry files
    # come from the separate laboratory checkout. Never copy or print secrets.
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    config = load_config(args.config)
    selected = args.chains or [c.chain_id for c in config.chains]
    known = {c.chain_id: c for c in config.chains}
    if len(selected) != len(set(selected)) or any(c not in known for c in selected):
        raise ValueError("select unique supported chain IDs")
    results = []
    for chain_id in selected:
        results.append(await inspect_chain(known[chain_id], config, args.wallet))
    print(json.dumps({"broadcast": False, "scope": "configured_networks_only",
                      "balances": results}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/app.yaml"))
    parser.add_argument("--chains", type=int, nargs="+")
    parser.add_argument("--wallet", help="Public wallet address only; defaults to configured gas wallet")
    asyncio.run(main(parser.parse_args()))
