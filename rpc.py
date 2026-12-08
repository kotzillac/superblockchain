# SPDX-License-Identifier: GPL-3.0-or-later

"""HTTP JSON-RPC 2.0 API for Dochacoin.

This module provides an asyncio-based HTTP server (aiohttp) that exposes
the blockchain state and transaction submission via JSON-RPC 2.0, with
both Dochacoin-native and Ethereum-compatible method names.

The server runs in the main asyncio thread (separate from the trio P2P thread)
and communicates with the node through the synchronous NodeController API.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web
from aiohttp.web_request import Request
from aiohttp.web_response import Response

import chain
import db
import identity
import node
import p2p
import smartcontract

log = logging.getLogger("dochacoin.rpc")

# JSON-RPC 2.0 error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32604

# Log filter types
FILTER_BLOCK = "block"
FILTER_PENDING = "pending"
FILTER_LOGS = "logs"

# Chain ID for Dochacoin
CHAIN_ID = 1337

# Default gas price (nanodoch per gas unit)
DEFAULT_GAS_PRICE = 1

# Rate limiting: requests per minute per IP
RATE_LIMIT_RPM = 600


@dataclass
class RateLimiter:
    """Simple token-bucket rate limiter per IP."""
    requests: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    limit: int = RATE_LIMIT_RPM
    window: float = 60.0

    def check(self, ip: str) -> bool:
        now = time.monotonic()
        window_start = now - self.window
        # Clean old entries
        self.requests[ip] = [t for t in self.requests[ip] if t > window_start]
        if len(self.requests[ip]) >= self.limit:
            return False
        self.requests[ip].append(now)
        return True


RATE_LIMITER = RateLimiter()


def jsonrpc_response(id_: Any, result: Any = None, error: dict | None = None) -> dict:
    """Build a JSON-RPC 2.0 response object."""
    resp = {"jsonrpc": "2.0", "id": id_}
    if error is not None:
        resp["error"] = error
    else:
        resp["result"] = result
    return resp


def jsonrpc_error(id_: Any, code: int, message: str, data: Any = None) -> dict:
    """Build a JSON-RPC 2.0 error response."""
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return jsonrpc_response(id_, error=err)


def hex_bytes(data: bytes | None) -> str:
    """Encode bytes as 0x-prefixed hex string."""
    if data is None:
        return "0x"
    return "0x" + data.hex()


def decode_events(raw: bytes) -> list[dict]:
    """Decode events from the stored format.

    Format: [count][tx_index][topic_count][topic...][data_len][data]
    Returns list of event dicts with: tx_index, topics, data
    """
    if not raw or raw == b"":
        return []

    events = []
    offset = 0

    try:
        if len(raw) < 4:
            return []

        count = int.from_bytes(raw[offset:offset+4], "big")
        offset += 4

        for _ in range(count):
            if offset + 4 > len(raw):
                break
            tx_index = int.from_bytes(raw[offset:offset+4], "big")
            offset += 4

            if offset + 4 > len(raw):
                break
            topic_count = int.from_bytes(raw[offset:offset+4], "big")
            offset += 4

            topics = []
            for _ in range(topic_count):
                if offset + 4 > len(raw):
                    break
                topic_len = int.from_bytes(raw[offset:offset+4], "big")
                offset += 4
                if offset + topic_len > len(raw):
                    break
                topic = raw[offset:offset+topic_len]
                offset += topic_len
                topics.append(topic)

            if offset + 4 > len(raw):
                break
            data_len = int.from_bytes(raw[offset:offset+4], "big")
            offset += 4
            if offset + data_len > len(raw):
                break
            data = raw[offset:offset+data_len]
            offset += data_len

            events.append({
                "tx_index": tx_index,
                "topics": topics,
                "data": data,
            })
    except Exception:
        # Malformed events data - log and continue
        log.warning("Failed to parse events data", exc_info=True)

    return events


def hex_int(value: int) -> str:
    """Encode integer as 0x-prefixed hex string."""
    return "0x" + format(value, "x")


def parse_hex_int(value: str | int | None) -> int:
    """Parse a hex string (with or without 0x) or int to integer."""
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    s = str(value).strip()
    if s.startswith("0x") or s.startswith("0X"):
        s = s[2:]
    return int(s, 16) if s else 0


def parse_hex_bytes(value: str | bytes | None) -> bytes:
    """Parse a hex string (with or without 0x) to bytes."""
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    s = str(value).strip()
    if s.startswith("0x") or s.startswith("0X"):
        s = s[2:]
    return bytes.fromhex(s) if s else b""


class RPCServer:
    """JSON-RPC 2.0 HTTP + WebSocket server for Dochacoin."""

    def __init__(
        self,
        controller: node.NodeController,
        host: str = "127.0.0.1",
        port: int = 8545,
        cors_origins: list[str] | None = None,
    ):
        self.controller = controller
        self.host = host
        self.port = port
        self.cors_origins = cors_origins or ["*"]
        self.app: web.Application | None = None
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None
        # WebSocket subscriptions
        self._ws_subscriptions: dict[web.WebSocketResponse, set[str]] = {}
        self._ws_lock = asyncio.Lock()
        # Filter management for eth_newFilter / eth_getFilterChanges
        self._filters: dict[str, dict] = {}
        self._filter_counter = 0
        self._filter_lock = asyncio.Lock()

    async def start(self) -> None:
        """Start the HTTP server."""
        self.app = web.Application(middlewares=[self._cors_middleware, self._rate_limit_middleware])
        self.app.router.add_post("/", self._handle_http)
        self.app.router.add_get("/ws", self._handle_websocket)
        self.app.router.add_options("/", self._handle_options)

        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, self.host, self.port)
        await self.site.start()
        log.info("RPC server listening on http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        """Stop the HTTP server."""
        # Close all WebSocket connections
        async with self._ws_lock:
            for ws in list(self._ws_subscriptions.keys()):
                await ws.close()
            self._ws_subscriptions.clear()
        if self.site:
            await self.site.stop()
        if self.runner:
            await self.runner.cleanup()
        log.info("RPC server stopped")

    @web.middleware
    async def _cors_middleware(self, request: Request, handler):
        """CORS middleware for cross-origin requests."""
        origin = request.headers.get("Origin", "")
        allow_origin = (
            "*" if "*" in self.cors_origins else origin if origin in self.cors_origins else ""
        )
        if request.method == "OPTIONS":
            return web.Response(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": allow_origin or "*",
                    "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, Authorization",
                    "Access-Control-Max-Age": "86400",
                },
            )
        response = await handler(request)
        if allow_origin:
            response.headers["Access-Control-Allow-Origin"] = allow_origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
        return response

    @web.middleware
    async def _rate_limit_middleware(self, request: Request, handler):
        """Basic rate limiting by client IP."""
        # Skip rate limiting for WebSocket upgrade requests
        if request.path == "/ws":
            return await handler(request)

        # Get client IP
        ip = request.remote or "unknown"
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            ip = forwarded.split(",")[0].strip()

        if not RATE_LIMITER.check(ip):
            return web.json_response(
                jsonrpc_error(None, INTERNAL_ERROR, "Rate limit exceeded"),
                status=429,
                headers={"Retry-After": "60"},
            )
        return await handler(request)

    async def _handle_options(self, request: Request) -> Response:
        """Handle OPTIONS preflight requests."""
        return web.Response(
            status=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization",
            },
        )

    async def _handle_http(self, request: Request) -> Response:
        """Handle JSON-RPC HTTP POST requests."""
        if request.content_type != "application/json":
            return web.json_response(
                jsonrpc_error(None, INVALID_REQUEST, "Content-Type must be application/json"),
                status=400,
            )

        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                jsonrpc_error(None, PARSE_ERROR, "Parse error"),
                status=400,
            )

        # Support both single request and batch
        if isinstance(body, list):
            results = []
            for req in body:
                results.append(await self._process_request(req))
            return web.json_response(results)
        else:
            result = await self._process_request(body)
            return web.json_response(result)

    async def _process_request(self, req: dict) -> dict:
        """Process a single JSON-RPC request."""
        # Validate JSON-RPC 2.0 format
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            return jsonrpc_error(
                req.get("id"), INVALID_REQUEST, "Invalid Request: not JSON-RPC 2.0"
            )

        method = req.get("method")
        params = req.get("params", [])
        id_ = req.get("id")

        if not isinstance(method, str):
            return jsonrpc_error(id_, INVALID_REQUEST, "Invalid Request: method must be a string")

        # Normalize params to list
        if not isinstance(params, list):
            params = [params]

        try:
            result = await self._dispatch(method, params)
            return jsonrpc_response(id_, result)
        except RPCError as e:
            return jsonrpc_error(id_, e.code, e.message, e.data)
        except Exception as e:
            log.exception("RPC method %s failed", method)
            return jsonrpc_error(id_, INTERNAL_ERROR, "Internal error", str(e))

    async def _dispatch(self, method: str, params: list) -> Any:
        """Dispatch a method call to the appropriate handler."""
        # Map of method names to handler functions
        handlers = {
            # Transaction submission
            "dochacoin_sendRawTransaction": self._send_raw_transaction,
            "eth_sendRawTransaction": self._send_raw_transaction,

            # Balance queries
            "dochacoin_getBalance": self._get_balance,
            "eth_getBalance": self._get_balance,

            # Contract calls (read-only)
            "dochacoin_call": self._call,
            "eth_call": self._call,

            # Block queries
            "dochacoin_getBlockByNumber": self._get_block_by_number,
            "eth_getBlockByNumber": self._get_block_by_number,

            # Transaction queries
            "dochacoin_getTransactionByHash": self._get_transaction_by_hash,
            "eth_getTransactionByHash": self._get_transaction_by_hash,
            "dochacoin_getTransactionReceipt": self._get_transaction_receipt,
            "eth_getTransactionReceipt": self._get_transaction_receipt,

            # Contract code/storage
            "dochacoin_getCode": self._get_code,
            "eth_getCode": self._get_code,
            "dochacoin_getStorageAt": self._get_storage_at,
            "eth_getStorageAt": self._get_storage_at,

            # Chain info
            "dochacoin_blockNumber": self._block_number,
            "eth_blockNumber": self._block_number,
            "dochacoin_chainId": self._chain_id,
            "eth_chainId": self._chain_id,
            "dochacoin_gasPrice": self._gas_price,
            "eth_gasPrice": self._gas_price,

            # Gas estimation
            "dochacoin_estimateGas": self._estimate_gas,
            "eth_estimateGas": self._estimate_gas,

            # Nonce / transaction count
            "dochacoin_getTransactionCount": self._get_transaction_count,
            "eth_getTransactionCount": self._get_transaction_count,

            # Block transaction count
            "dochacoin_getBlockTransactionCountByNumber": self._get_block_transaction_count,
            "eth_getBlockTransactionCountByNumber": self._get_block_transaction_count,

            # Logs / Events (DOC-11)
            "eth_getLogs": self._get_logs,
            # "eth_newFilter": self._new_filter,
            # "eth_newBlockFilter": self._new_block_filter,
            # "eth_newPendingTransactionFilter": self._new_pending_transaction_filter,
            # "eth_getFilterChanges": self._get_filter_changes,
            # "eth_uninstallFilter": self._uninstall_filter,
        }

        handler = handlers.get(method)
        if handler is None:
            raise RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

        return await handler(params)

    # -----------------------------------------------------------------------
    # Handler implementations
    # -----------------------------------------------------------------------

    async def _send_raw_transaction(self, params: list) -> str:
        """Submit a signed raw transaction."""
        if len(params) != 1:
            raise RPCError(INVALID_PARAMS, "sendRawTransaction requires exactly 1 parameter")
        raw_tx = parse_hex_bytes(params[0])
        if not raw_tx:
            raise RPCError(INVALID_PARAMS, "Empty transaction data")

        try:
            tx = chain.Transaction.deserialize(raw_tx)
        except Exception as e:
            raise RPCError(INVALID_PARAMS, f"Invalid transaction format: {e}") from e

        # Verify the transaction is signed
        if not tx.verify():
            raise RPCError(INVALID_PARAMS, "Transaction signature verification failed")

        # Add to mempool via chain (this also checks nonce, balance, etc.)
        if not chain.add_transaction(tx):
            raise RPCError(
                INVALID_PARAMS, "Transaction rejected: nonce, balance, or validation failure"
            )

        # Broadcast to network
        p2p.broadcast_transaction(tx.to_dict())

        return tx.hash().hex()

    async def _get_balance(self, params: list) -> str:
        """Get balance of an address."""
        if len(params) < 1 or len(params) > 2:
            raise RPCError(INVALID_PARAMS, "getBalance requires 1 or 2 parameters")
        address = parse_hex_bytes(params[0])
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid address length")

        # Second parameter is block tag (ignored for now, always latest)
        balance = chain.balance_of(address)
        return hex_int(balance)

    async def _call(self, params: list) -> str:
        """Execute a contract call (read-only, no state change)."""
        if len(params) < 1:
            raise RPCError(INVALID_PARAMS, "call requires at least 1 parameter")

        call_obj = params[0]
        if not isinstance(call_obj, dict):
            raise RPCError(INVALID_PARAMS, "call parameter must be an object")

        # Parse call parameters
        to = call_obj.get("to")
        data = call_obj.get("data", "0x")
        gas = parse_hex_int(call_obj.get("gas", hex_int(chain.MAX_TX_GAS)))
        parse_hex_int(call_obj.get("gasPrice", hex_int(DEFAULT_GAS_PRICE)))

        if not to:
            raise RPCError(INVALID_PARAMS, "call requires 'to' field")

        address = parse_hex_bytes(to)
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid 'to' address length")

        calldata = parse_hex_bytes(data)

        # Use the controller's wallet as the caller for read-only calls
        caller = self.controller.wallet.address

        # Execute the contract call without persisting
        import smartcontract
        code = db.read_code(address)
        if code is None:
            return "0x"  # Contract doesn't exist

        result = smartcontract.execute_contract(
            code, address, caller, calldata, min(gas, chain.MAX_TX_GAS), db.read_raw
        )

        if result.success:
            return hex_bytes(result.return_data[:8])
        else:
            # Return empty for revert (eth_call returns empty on revert)
            return "0x"

    async def _get_block_by_number(self, params: list) -> dict | None:
        """Get block by number or tag."""
        if len(params) < 1 or len(params) > 2:
            raise RPCError(INVALID_PARAMS, "getBlockByNumber requires 1 or 2 parameters")

        block_param = params[0]
        full_tx = params[1] if len(params) > 1 else False

        height = self._parse_block_param(block_param)
        if height is None:
            return None

        with chain._lock:
            if height < 0 or height >= len(chain.blockchain):
                return None
            block = chain.blockchain[height]

        return self._block_to_rpc(block, full_tx)

    async def _get_transaction_by_hash(self, params: list) -> dict | None:
        """Get transaction by hash."""
        if len(params) != 1:
            raise RPCError(INVALID_PARAMS, "getTransactionByHash requires exactly 1 parameter")
        tx_hash = parse_hex_bytes(params[0])
        if len(tx_hash) != 32:
            raise RPCError(INVALID_PARAMS, "Invalid transaction hash length")

        # Search in blockchain
        with chain._lock:
            for block in chain.blockchain:
                for tx in block.transactions:
                    if tx.hash() == tx_hash:
                        return self._transaction_to_rpc(tx, block)
        return None

    async def _get_transaction_receipt(self, params: list) -> dict | None:
        """Get transaction receipt."""
        if len(params) != 1:
            raise RPCError(INVALID_PARAMS, "getTransactionReceipt requires exactly 1 parameter")
        tx_hash = parse_hex_bytes(params[0])
        if len(tx_hash) != 32:
            raise RPCError(INVALID_PARAMS, "Invalid transaction hash length")

        with chain._lock:
            for block in chain.blockchain:
                for idx, tx in enumerate(block.transactions):
                    if tx.hash() == tx_hash:
                        return self._transaction_receipt_to_rpc(tx, block, idx)
        return None

    async def _get_code(self, params: list) -> str:
        """Get contract code at address."""
        if len(params) < 1 or len(params) > 2:
            raise RPCError(INVALID_PARAMS, "getCode requires 1 or 2 parameters")
        address = parse_hex_bytes(params[0])
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid address length")

        code = db.read_code(address)
        return hex_bytes(code) if code else "0x"

    async def _get_storage_at(self, params: list) -> str:
        """Get contract storage at position."""
        if len(params) < 2 or len(params) > 3:
            raise RPCError(INVALID_PARAMS, "getStorageAt requires 2 or 3 parameters")
        address = parse_hex_bytes(params[0])
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid address length")

        position = parse_hex_int(params[1])
        # Third parameter is block tag (ignored for now)

        value = db.read_storage(address, position)
        return hex_int(value)

    async def _block_number(self, params: list) -> str:
        """Get current block number."""
        with chain._lock:
            height = len(chain.blockchain) - 1
        return hex_int(height)

    async def _chain_id(self, params: list) -> str:
        """Get chain ID."""
        return hex_int(CHAIN_ID)

    async def _gas_price(self, params: list) -> str:
        """Get current gas price."""
        return hex_int(DEFAULT_GAS_PRICE)

    async def _estimate_gas(self, params: list) -> str:
        """Estimate gas for a call."""
        if len(params) < 1:
            raise RPCError(INVALID_PARAMS, "estimateGas requires at least 1 parameter")

        call_obj = params[0]
        if not isinstance(call_obj, dict):
            raise RPCError(INVALID_PARAMS, "estimateGas parameter must be an object")

        to = call_obj.get("to")
        data = call_obj.get("data", "0x")
        gas = parse_hex_int(call_obj.get("gas", hex_int(chain.MAX_TX_GAS)))

        if not to:
            raise RPCError(INVALID_PARAMS, "estimateGas requires 'to' field")

        address = parse_hex_bytes(to)
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid 'to' address length")

        calldata = parse_hex_bytes(data)
        caller = self.controller.wallet.address

        code = db.read_code(address)
        if code is None:
            return hex_int(21000)  # Base cost for contract creation / simple transfer

        import smartcontract
        # Do a dry run with max gas to see how much is used
        result = smartcontract.execute_contract(
            code, address, caller, calldata, min(gas, chain.MAX_TX_GAS), db.read_raw
        )

        if result.success:
            # Return gas used with some buffer
            gas_used = result.gas_used
            return hex_int(min(gas_used + 10000, chain.MAX_TX_GAS))
        else:
            # Revert: return a high estimate
            return hex_int(min(gas, chain.MAX_TX_GAS))

    async def _get_transaction_count(self, params: list) -> str:
        """Get transaction count (nonce) for an address."""
        if len(params) < 1 or len(params) > 2:
            raise RPCError(INVALID_PARAMS, "getTransactionCount requires 1 or 2 parameters")
        address = parse_hex_bytes(params[0])
        if len(address) != 20:
            raise RPCError(INVALID_PARAMS, "Invalid address length")

        nonce = chain.next_nonce(address)
        return hex_int(nonce)

    async def _get_block_transaction_count(self, params: list) -> str:
        """Get number of transactions in a block."""
        if len(params) != 1:
            raise RPCError(
                INVALID_PARAMS, "getBlockTransactionCountByNumber requires exactly 1 parameter"
            )

        height = self._parse_block_param(params[0])
        if height is None:
            return "0x0"

        with chain._lock:
            if height < 0 or height >= len(chain.blockchain):
                return "0x0"
            count = len(chain.blockchain[height].transactions)

        return hex_int(count)

    async def _get_logs(self, params: list) -> list:
        """Get logs matching filter (eth_getLogs).

        Parameters: [{fromBlock, toBlock, address, topics, blockHash}]
        Returns: list of log objects with address, topics, data,
        blockNumber, transactionIndex, logIndex
        """
        if len(params) != 1:
            raise RPCError(INVALID_PARAMS, "eth_getLogs requires exactly 1 parameter")

        filter_obj = params[0]
        if not isinstance(filter_obj, dict):
            raise RPCError(INVALID_PARAMS, "Filter must be an object")

        # Parse filter parameters
        from_block = filter_obj.get("fromBlock", "latest")
        to_block = filter_obj.get("toBlock", "latest")
        address_filter = filter_obj.get("address")
        topics_filter = filter_obj.get("topics")
        block_hash = filter_obj.get("blockHash")

        # Parse block range
        from_height = self._parse_block_param(from_block)
        to_height = self._parse_block_param(to_block)

        # If blockHash is specified, it overrides fromBlock/toBlock
        if block_hash:
            block_hash_bytes = parse_hex_bytes(block_hash)
            if not block_hash_bytes or len(block_hash_bytes) != 32:
                raise RPCError(INVALID_PARAMS, "Invalid blockHash")
            # Find block by hash
            with chain._lock:
                for i, blk in enumerate(chain.blockchain):
                    if blk.hash() == block_hash_bytes:
                        from_height = to_height = i
                        break
                else:
                    return []  # Block not found

        # Default to latest block if not specified
        with chain._lock:
            latest = len(chain.blockchain) - 1
        if from_height is None:
            from_height = latest
        if to_height is None:
            to_height = latest

        # Parse address filter
        address_bytes = None
        if address_filter:
            if isinstance(address_filter, list):
                address_bytes = [parse_hex_bytes(a) for a in address_filter]
            else:
                address_bytes = [parse_hex_bytes(address_filter)]
            for a in address_bytes:
                if not a or len(a) != 20:
                    raise RPCError(INVALID_PARAMS, "Invalid address in filter")

        # Parse topics filter (topics can be null for wildcards)
        parsed_topics: list[bytes | list[bytes] | None] = []
        if topics_filter and isinstance(topics_filter, list):
            for topic in topics_filter:
                if topic is None:
                    parsed_topics.append(None)  # Wildcard
                elif isinstance(topic, list):
                    # OR of multiple topics at this position
                    parsed_topics.append([parse_hex_bytes(t) for t in topic if t])
                else:
                    t = parse_hex_bytes(topic)
                    if t and len(t) == 32:
                        parsed_topics.append(t)
                    else:
                        parsed_topics.append(None)  # Invalid = wildcard

        # Collect matching logs
        result = []
        log_index = 0

        with chain._lock:
            start = max(0, from_height if from_height is not None else 0)
            end = min(len(chain.blockchain) - 1, to_height if to_height is not None else latest)
            if start > end:
                return []

            for height in range(start, end + 1):
                block = chain.blockchain[height]
                # Read events for this block
                events_key = db.events_db_key(height)
                raw = db.read_raw(events_key)
                if not raw or raw == 0:
                    continue
                # read_raw returns int, convert to bytes
                if isinstance(raw, int):
                    raw_bytes = raw.to_bytes((raw.bit_length() + 7) // 8, "big")
                else:
                    raw_bytes = raw
                events = decode_events(raw_bytes)
                if not events:
                    continue

                for event in events:
                    tx_idx = event["tx_index"]
                    topics = event["topics"]
                    data = event["data"]

                    # Get the transaction to find the contract address
                    if tx_idx >= len(block.transactions):
                        continue
                    tx = block.transactions[tx_idx]

                    # For contract calls, the address is the contract address (receiver)
                    # For deployments, it's the new contract address
                    log_address = tx.receiver
                    if tx.kind == 1:  # deploy
                        log_address = smartcontract.contract_address(tx.data)

                    # Check address filter
                    if address_bytes is not None and log_address not in address_bytes:
                        continue

                    # Check topics filter
                    if parsed_topics is not None:
                        match = True
                        for i, topic_filter in enumerate(parsed_topics):
                            if topic_filter is None:
                                continue  # Wildcard
                            if i >= len(topics):
                                match = False
                                break
                            if isinstance(topic_filter, list):
                                if topics[i] not in topic_filter:
                                    match = False
                                    break
                            elif topics[i] != topic_filter:
                                match = False
                                break
                        if not match:
                            continue

                    # Add to results
                    result.append({
                        "address": hex_bytes(log_address),
                        "topics": [hex_bytes(t) for t in topics],
                        "data": hex_bytes(data),
                        "blockNumber": hex_int(height),
                        "transactionHash": hex_bytes(block.transactions[tx_idx].hash()),
                        "transactionIndex": hex_int(tx_idx),
                        "blockHash": hex_bytes(block.hash()),
                        "logIndex": hex_int(log_index),
                        "removed": False,
                    })
                    log_index += 1

        return result

    # -----------------------------------------------------------------------
    # WebSocket handling
    # -----------------------------------------------------------------------

    async def _handle_websocket(self, request: Request) -> web.WebSocketResponse:
        """Handle WebSocket connections for subscriptions."""
        ws = web.WebSocketResponse()
        await ws.prepare(request)

        async with self._ws_lock:
            self._ws_subscriptions[ws] = set()

        log.info("WebSocket client connected: %s", request.remote)

        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    await self._handle_ws_message(ws, msg.data)
                elif msg.type == web.WSMsgType.ERROR:
                    log.warning("WebSocket error: %s", ws.exception())
        finally:
            async with self._ws_lock:
                self._ws_subscriptions.pop(ws, None)
            log.info("WebSocket client disconnected: %s", request.remote)

        return ws

    async def _handle_ws_message(self, ws: web.WebSocketResponse, data: str) -> None:
        """Handle incoming WebSocket message (JSON-RPC request)."""
        try:
            req = json.loads(data)
        except json.JSONDecodeError:
            await ws.send_json(jsonrpc_error(None, PARSE_ERROR, "Parse error"))
            return

        method = req.get("method")
        params = req.get("params", [])
        id_ = req.get("id")

        if method == "eth_subscribe":
            result = await self._ws_subscribe(ws, params)
            await ws.send_json(jsonrpc_response(id_, result))
        elif method == "eth_unsubscribe":
            result = await self._ws_unsubscribe(ws, params)
            await ws.send_json(jsonrpc_response(id_, "0x1" if result else "0x0"))
        else:
            # Regular RPC call over WebSocket
            try:
                result = await self._dispatch(
                    method, params if isinstance(params, list) else [params]
                )
                await ws.send_json(jsonrpc_response(id_, result))
            except RPCError as e:
                await ws.send_json(jsonrpc_error(id_, e.code, e.message, e.data))
            except Exception as e:
                log.exception("WebSocket RPC error")
                await ws.send_json(jsonrpc_error(id_, INTERNAL_ERROR, "Internal error", str(e)))

    async def _ws_subscribe(self, ws: web.WebSocketResponse, params: list) -> str:
        """Handle eth_subscribe request."""
        if not params:
            raise RPCError(INVALID_PARAMS, "eth_subscribe requires at least 1 parameter")

        sub_type = params[0]
        valid_types = {"newHeads", "logs", "pendingTransactions"}

        if sub_type not in valid_types:
            raise RPCError(INVALID_PARAMS, f"Unknown subscription type: {sub_type}")

        async with self._ws_lock:
            if ws in self._ws_subscriptions:
                self._ws_subscriptions[ws].add(sub_type)

        # Generate subscription ID
        import uuid
        sub_id = "0x" + uuid.uuid4().hex
        return sub_id

    async def _ws_unsubscribe(self, ws: web.WebSocketResponse, params: list) -> str:
        """Handle eth_unsubscribe request."""
        if not params:
            raise RPCError(INVALID_PARAMS, "eth_unsubscribe requires 1 parameter")

        params[0]  # Subscription ID (not used in our simple implementation)

        async with self._ws_lock:
            if ws in self._ws_subscriptions:
                # In a full implementation, we'd track by sub_id
                # For now, just return success
                pass

        return "0x1"

    async def broadcast_new_head(self, block: chain.Block) -> None:
        """Broadcast new block header to WebSocket subscribers."""
        async with self._ws_lock:
            for ws, subs in self._ws_subscriptions.items():
                if "newHeads" in subs and not ws.closed:
                    try:
                        header = self._block_header_to_rpc(block)
                        await ws.send_json({
                            "jsonrpc": "2.0",
                            "method": "eth_subscription",
                            "params": {
                                "subscription": "0x" + block.hash().hex()[:32],
                                "result": header,
                            },
                        })
                    except Exception:
                        log.debug("Failed to send newHeads to client", exc_info=True)

    async def broadcast_pending_transaction(self, tx: chain.Transaction) -> None:
        """Broadcast pending transaction to WebSocket subscribers."""
        async with self._ws_lock:
            for ws, subs in self._ws_subscriptions.items():
                if "pendingTransactions" in subs and not ws.closed:
                    try:
                        await ws.send_json({
                            "jsonrpc": "2.0",
                            "method": "eth_subscription",
                            "params": {
                                "subscription": "0x" + tx.hash().hex()[:32],
                                "result": tx.hash().hex(),
                            },
                        })
                    except Exception:
                        log.debug("Failed to send pendingTransaction to client", exc_info=True)

    async def broadcast_logs(self, block: chain.Block) -> None:
        """Broadcast logs from a block to WebSocket subscribers."""
        # Read events from the block's event storage
        events_key = db.events_db_key(block.height)
        raw = db.read_raw(events_key)
        if raw == 0:
            return

        # Decode events (format: [count][tx_index][topic_count][topic...][data_len][data])
        # This is a simplified version - in practice we'd need the full decoder
        async with self._ws_lock:
            for ws, subs in self._ws_subscriptions.items():
                if "logs" in subs and not ws.closed:
                    try:
                        # For now, send a minimal log entry
                        await ws.send_json({
                            "jsonrpc": "2.0",
                            "method": "eth_subscription",
                            "params": {
                                "subscription": "0x" + block.hash().hex()[:32],
                                "result": {
                                    "blockHash": block.hash().hex(),
                                    "blockNumber": hex_int(block.height),
                                    "transactionHash": "0x",
                                    "transactionIndex": "0x0",
                                    "logIndex": "0x0",
                                    "address": "0x",
                                    "topics": [],
                                    "data": "0x",
                                },
                            },
                        })
                    except Exception:
                        log.debug("Failed to send logs to client", exc_info=True)

    # -----------------------------------------------------------------------
    # Helper methods
    # -----------------------------------------------------------------------

    def _parse_block_param(self, param: str | int) -> int | None:
        """Parse block parameter (number, 'latest', 'earliest', 'pending')."""
        if isinstance(param, int):
            return param
        s = str(param).strip().lower()
        if s in ("latest", "pending"):
            with chain._lock:
                return len(chain.blockchain) - 1
        if s == "earliest":
            return 0
        return parse_hex_int(s)

    def _block_to_rpc(self, block: chain.Block, full_tx: bool) -> dict:
        """Convert a Block to RPC format."""
        txs: list[dict | str] = []
        if full_tx:
            for tx in block.transactions:
                txs.append(self._transaction_to_rpc(tx, block))
        else:
            txs = [tx.hash().hex() for tx in block.transactions]

        return {
            "number": hex_int(block.height),
            "hash": block.hash().hex(),
            "parentHash": block.previous_hash.hex(),
            "nonce": hex_int(block.nonce),
            "sha3Uncles": "0x" + "0" * 64,  # No uncles in Dochacoin
            "logsBloom": "0x" + "0" * 512,   # No bloom filter
            "transactionsRoot": block.merkle_root.hex(),
            "stateRoot": "0x" + "0" * 64,    # Not tracked separately
            "receiptsRoot": "0x" + "0" * 64, # Not tracked separately
            "miner": block.miner.hex(),
            "difficulty": hex_int(1),        # Not used in PoW
            "totalDifficulty": hex_int(chain.chain_weight(chain.blockchain[:block.height+1])),
            "extraData": "0x",
            "size": hex_int(len(block.serialize())),
            "gasLimit": hex_int(chain.MAX_BLOCK_GAS),
            "gasUsed": hex_int(sum(tx.gas for tx in block.transactions)),
            "timestamp": hex_int(block.timestamp),
            "transactions": txs,
            "uncles": [],
            "baseFeePerGas": hex_int(DEFAULT_GAS_PRICE),
        }

    def _block_header_to_rpc(self, block: chain.Block) -> dict:
        """Convert a Block header to RPC format (for newHeads)."""
        return {
            "number": hex_int(block.height),
            "hash": block.hash().hex(),
            "parentHash": block.previous_hash.hex(),
            "nonce": hex_int(block.nonce),
            "sha3Uncles": "0x" + "0" * 64,
            "logsBloom": "0x" + "0" * 512,
            "transactionsRoot": block.merkle_root.hex(),
            "stateRoot": "0x" + "0" * 64,
            "receiptsRoot": "0x" + "0" * 64,
            "miner": block.miner.hex(),
            "difficulty": hex_int(1),
            "totalDifficulty": hex_int(chain.chain_weight(chain.blockchain[:block.height+1])),
            "extraData": "0x",
            "size": hex_int(len(block.serialize())),
            "gasLimit": hex_int(chain.MAX_BLOCK_GAS),
            "gasUsed": hex_int(sum(tx.gas for tx in block.transactions)),
            "timestamp": hex_int(block.timestamp),
            "baseFeePerGas": hex_int(DEFAULT_GAS_PRICE),
        }

    def _transaction_to_rpc(self, tx: chain.Transaction, block: chain.Block) -> dict:
        """Convert a Transaction to RPC format."""
        return {
            "hash": tx.hash().hex(),
            "nonce": hex_int(tx.nonce),
            "blockHash": block.hash().hex(),
            "blockNumber": hex_int(block.height),
            "transactionIndex": hex_int(block.transactions.index(tx)),
            "from": tx.sender.hex(),
            "to": tx.receiver.hex() if tx.kind != 1 else None,
            "value": hex_int(tx.amount),
            "gas": hex_int(tx.gas),
            "gasPrice": hex_int(tx.gas_price),
            "input": "0x" + tx.data.hex(),
            "v": "0x1",  # Simplified - not using EIP-155
            "r": "0x" + tx.signature[:32].hex(),
            "s": "0x" + tx.signature[32:].hex(),
            "type": hex_int(0),  # Legacy transaction type
        }

    def _transaction_receipt_to_rpc(
        self, tx: chain.Transaction, block: chain.Block, tx_index: int
    ) -> dict:
        """Convert a Transaction to receipt format."""
        # Read events for this transaction from the block's event storage
        events_key = db.events_db_key(block.height)
        raw = db.read_raw(events_key)
        logs: list[dict] = []
        if raw != 0:
            # Decode events (simplified)
            pass

        return {
            "transactionHash": tx.hash().hex(),
            "transactionIndex": hex_int(tx_index),
            "blockHash": block.hash().hex(),
            "blockNumber": hex_int(block.height),
            "from": tx.sender.hex(),
            "to": tx.receiver.hex() if tx.kind != 1 else None,
            "cumulativeGasUsed": hex_int(
                sum(t.gas for t in block.transactions[: tx_index + 1])
            ),
            "gasUsed": hex_int(tx.gas - tx.gas_left),
            "contractAddress": (
                None if tx.kind != 1 else identity.address_from_pubkey(tx.pubkey).hex()
            ),
            "logs": logs,
            "status": hex_int(1 if tx.status == 0 else 0),
            "effectiveGasPrice": hex_int(tx.gas_price),
            "type": hex_int(0),
        }


class RPCError(Exception):
    """RPC error with JSON-RPC error code."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


async def start_rpc_server(
    controller: node.NodeController,
    host: str = "127.0.0.1",
    port: int = 8545,
    cors_origins: list[str] | None = None,
) -> RPCServer:
    """Start the RPC server and return it."""
    server = RPCServer(controller, host, port, cors_origins)
    await server.start()
    return server
