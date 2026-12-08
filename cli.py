# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI wallet subcommands for headless node."""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from node import NodeController


def add_wallet_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Add wallet subcommand group to the main parser."""
    wallet = subparsers.add_parser("wallet", help="Wallet operations")
    wallet_sub = wallet.add_subparsers(dest="wallet_command", required=True)

    # wallet send <to> <amount>
    send = wallet_sub.add_parser("send", help="Transfer funds")
    send.add_argument("to", help="Recipient address (hex with 0x prefix)")
    send.add_argument("amount", help="Amount in nanodoch")

    # wallet deploy <contract.bin>
    deploy = wallet_sub.add_parser("deploy", help="Deploy contract")
    deploy.add_argument("contract", help="Path to contract bytecode file (.bin)")

    # wallet call <address> <calldata>
    call = wallet_sub.add_parser("call", help="Call contract")
    call.add_argument("address", help="Contract address (hex with 0x prefix)")
    call.add_argument("calldata", help="Calldata (hex with 0x prefix)")

    # wallet balance [address]
    balance = wallet_sub.add_parser("balance", help="Check balance")
    balance.add_argument("address", nargs="?", help="Address to check (default: wallet address)")

    # wallet nonce [address]
    nonce = wallet_sub.add_parser("nonce", help="Check nonce")
    nonce.add_argument("address", nargs="?", help="Address to check (default: wallet address)")


def parse_wallet_args(argv: list[str]) -> argparse.Namespace:
    """Parse wallet subcommand arguments."""
    parser = argparse.ArgumentParser(prog="dochacoin wallet")
    add_wallet_subparser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


def run_wallet_command(args: argparse.Namespace, data_dir: str) -> int:
    """Execute a wallet subcommand."""
    from node import NodeController

    controller = NodeController(data_dir, port=0, bootstrap_addrs=[], enable_mdns=False)
    controller.start(offline=True)

    try:
        if args.wallet_command == "send":
            return cmd_wallet_send(controller, args)
        elif args.wallet_command == "deploy":
            return cmd_wallet_deploy(controller, args)
        elif args.wallet_command == "call":
            return cmd_wallet_call(controller, args)
        elif args.wallet_command == "balance":
            return cmd_wallet_balance(controller, args)
        elif args.wallet_command == "nonce":
            return cmd_wallet_nonce(controller, args)
    finally:
        controller.stop()
    return 0


def cmd_wallet_send(controller: NodeController, args: argparse.Namespace) -> int:
    """Send a transfer transaction."""
    to_hex = args.to[2:] if args.to.startswith("0x") else args.to
    amount = int(args.amount)
    tx_hash = controller.submit_transfer(to_hex, amount)
    print(tx_hash)
    return 0


def cmd_wallet_deploy(controller: NodeController, args: argparse.Namespace) -> int:
    """Deploy a contract."""
    with open(args.contract, "rb") as f:
        bytecode = f.read()
    addr = controller.deploy(bytecode.hex())
    print(addr)
    return 0


def cmd_wallet_call(controller: NodeController, args: argparse.Namespace) -> int:
    """Call a contract."""
    addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    calldata_hex = args.calldata[2:] if args.calldata.startswith("0x") else args.calldata
    calldata = bytes.fromhex(calldata_hex)
    tx_hash = controller.call(addr_hex, calldata)
    print(tx_hash)
    return 0


def cmd_wallet_balance(controller: NodeController, args: argparse.Namespace) -> int:
    """Check balance."""
    if args.address:
        addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    else:
        addr_hex = controller.wallet.address.hex()
    balance = controller.balance(addr_hex)
    print(f"{balance} nanodoch ({balance / 1e9} DCH)")
    return 0


def cmd_wallet_nonce(controller: NodeController, args: argparse.Namespace) -> int:
    """Check nonce."""
    if args.address:
        addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    else:
        addr_hex = controller.wallet.address.hex()
    import chain
    nonce = chain.next_nonce(bytes.fromhex(addr_hex))
    print(nonce)
    return 0


if __name__ == "__main__":
    args = parse_wallet_args(sys.argv[1:])
    # For direct cli.py execution, we'd need a data_dir
    # This is mainly for testing; main.py handles the real entry point
    print("Use: python main.py wallet ...")
