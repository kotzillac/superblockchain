# Peer Scoring / Ban System Implementation Plan (DOC-6)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement a peer reputation scoring and ban system for the P2P network to protect against spam, invalid blocks/transactions, and malicious peers.

**Architecture:** Add a peer scoring subsystem to `P2PNode` class that tracks scores per peer, applies time decay (half-life ~1 hour), auto-bans peers below -1000 score with exponential backoff, and exposes metrics via `get_peer_scores()` and enhanced `get_status()`.

**Tech Stack:** Python 3.11+, trio (async), libp2p, threading (for sync facade), RocksDB (optional persistence - not required for MVP)

**Spec:** This plan implements DOC-6 requirements from the task description.

## Global Constraints

- All files must begin with `# SPDX-License-Identifier: GPL-3.0-or-later`
- Thread-safe: use existing `self._lock` (threading.Lock) for shared state
- Non-blocking: all scoring logic in trio async context, no blocking calls
- Follow existing patterns: use `time.monotonic()` for time, `self._lock` for thread safety
- No new dependencies beyond existing requirements.txt
- Tests run with `python -m unittest discover -s . -p "test_*.py" -v`
- CI requires: tests pass, `ruff check .`, `mypy`

## Review Focus

1. **Rapid score manipulation**: A peer sends many valid then invalid messages rapidly — score must reflect net behavior with decay preventing instant ban/recovery
2. **Clock skew / time jumps**: `time.monotonic()` is used but system sleep/wake could cause large gaps — decay must handle large Δt gracefully
3. **Ban evasion via reconnection**: Banned peer reconnects with new peer ID — ban is per-peer-ID, not IP (by design, but worth noting)
4. **Concurrent score updates**: Multiple trio tasks (sync, gossip handlers) update scores simultaneously — `_lock` must protect all score mutations
5. **Memory growth**: Unbounded peer score dict if many peers connect/disconnect — prune stale entries periodically

---

### Task 1: Add peer scoring data structures and constants to P2PNode

**Files:**
- Modify: `p2p.py:221-247` (P2PNode.__init__)
- Test: `test_p2p_node.py`

**Interfaces:**
- Produces: Instance attributes for peer scores, ban state, score constants

- [ ] **Step 1: Write failing test for score initialization**

```python
def test_peer_scoring_initialization(self):
    node = p2p.P2PNode()
    self.assertEqual(node._peer_scores, {})
    self.assertEqual(node._peer_bans, {})
    self.assertEqual(node._peer_ban_counts, {})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_peer_scoring_initialization -v`
Expected: FAIL — attributes don't exist

- [ ] **Step 3: Add scoring constants and instance attributes in P2PNode.__init__**

Add constants at module level (after SEEN_CACHE_MAX, ~line 54):
- `PEER_SCORE_HALF_LIFE = 3600.0`  # 1 hour in seconds
- `PEER_BAN_THRESHOLD = -1000`
- `PEER_BASE_BAN_DURATION = 3600.0`  # 1 hour
- `PEER_MAX_BAN_DURATION = 86400.0`  # 24 hours
- Score deltas:
  - `SCORE_VALID_BLOCK = 10`
  - `SCORE_INVALID_BLOCK = -50`
  - `SCORE_VALID_TX = 1`
  - `SCORE_INVALID_TX = -10`
  - `SCORE_GOOD_SYNC = 5`
  - `SCORE_BAD_SYNC = -20`

In `P2PNode.__init__`, add:
- `self._peer_scores: dict[str, float] = {}`
- `self._peer_last_score_update: dict[str, float] = {}`
- `self._peer_bans: dict[str, float] = {}`  # peer_id -> ban expiry timestamp
- `self._peer_ban_counts: dict[str, int] = {}`  # peer_id -> number of bans

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_peer_scoring_initialization -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): add peer scoring data structures and constants"
```

---

### Task 2: Implement score decay and core score update logic

**Files:**
- Modify: `p2p.py` (add methods to P2PNode)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `self._peer_scores`, `self._peer_last_score_update`, `self._lock`, `time.monotonic()`
- Produces: `_decay_score(peer_id)`, `_update_score(peer_id, delta)`, `_is_banned(peer_id)`, `_ban_peer(peer_id)`

- [ ] **Step 1: Write failing tests for decay and update**

```python
def test_score_decay(self):
    node = p2p.P2PNode()
    node._peer_scores["peer1"] = 100.0
    node._peer_last_score_update["peer1"] = time.monotonic() - 3600  # 1 hour ago
    node._decay_score("peer1")
    # After 1 half-life, score should be ~50
    self.assertAlmostEqual(node._peer_scores["peer1"], 50.0, delta=1.0)

def test_score_update_positive(self):
    node = p2p.P2PNode()
    node._update_score("peer1", 10)
    self.assertEqual(node._peer_scores["peer1"], 10.0)

def test_score_update_negative(self):
    node = p2p.P2PNode()
    node._update_score("peer1", -5)
    self.assertEqual(node._peer_scores["peer1"], -5.0)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_score_decay test_p2p_node.TestPeerScoring.test_score_update_positive test_p2p_node.TestPeerScoring.test_score_update_negative -v`
Expected: FAIL — methods don't exist

- [ ] **Step 3: Implement `_decay_score(peer_id: str) -> None`**

```python
def _decay_score(self, peer_id: str) -> None:
    with self._lock:
        last = self._peer_last_score_update.get(peer_id)
        if last is None:
            return
        now = time.monotonic()
        elapsed = now - last
        if elapsed <= 0:
            return
        # Exponential decay: score * 0.5^(elapsed / half_life)
        decay_factor = 0.5 ** (elapsed / PEER_SCORE_HALF_LIFE)
        self._peer_scores[peer_id] *= decay_factor
        self._peer_last_score_update[peer_id] = now
```

- [ ] **Step 4: Implement `_update_score(peer_id: str, delta: float) -> None`**

```python
def _update_score(self, peer_id: str, delta: float) -> None:
    with self._lock:
        self._decay_score(peer_id)  # Apply decay first
        self._peer_scores[peer_id] = self._peer_scores.get(peer_id, 0.0) + delta
        self._peer_last_score_update[peer_id] = time.monotonic()
        # Check ban threshold after update
        if self._peer_scores[peer_id] <= PEER_BAN_THRESHOLD:
            self._ban_peer(peer_id)
```

- [ ] **Step 5: Implement `_is_banned(peer_id: str) -> bool` and `_ban_peer(peer_id: str) -> None`**

```python
def _is_banned(self, peer_id: str) -> bool:
    with self._lock:
        expiry = self._peer_bans.get(peer_id, 0)
        if expiry > time.monotonic():
            return True
        if expiry > 0:  # expired ban
            del self._peer_bans[peer_id]
        return False

def _ban_peer(self, peer_id: str) -> None:
    with self._lock:
        count = self._peer_ban_counts.get(peer_id, 0) + 1
        self._peer_ban_counts[peer_id] = count
        # Exponential backoff: base * 2^(count-1), capped at max
        duration = min(PEER_BASE_BAN_DURATION * (2 ** (count - 1)), PEER_MAX_BAN_DURATION)
        self._peer_bans[peer_id] = time.monotonic() + duration
        log.warning("[peer-score] Banned peer %s for %.0fs (ban #%d)", peer_id, duration, count)
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_score_decay test_p2p_node.TestPeerScoring.test_score_update_positive test_p2p_node.TestPeerScoring.test_score_update_negative -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): implement score decay and core update logic"
```

---

### Task 3: Integrate scoring into GossipSub message handlers (tx/block validation)

**Files:**
- Modify: `p2p.py` (_read_topic, topic validators)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `self.on_tx_received`, `self.on_block_received`, `_update_score`, score constants
- Produces: Score updates on valid/invalid tx/block callbacks

- [ ] **Step 1: Write failing tests for tx/block scoring**

```python
def test_valid_tx_increases_score(self):
    node = p2p.P2PNode(on_tx_received=lambda tx: True)
    # Simulate receiving a valid tx
    node._read_topic_callback(tx_data, peer_id="peer1")
    self.assertEqual(node._peer_scores["peer1"], SCORE_VALID_TX)

def test_invalid_tx_decreases_score(self):
    node = p2p.P2PNode(on_tx_received=lambda tx: False)
    node._read_topic_callback(tx_data, peer_id="peer1")
    self.assertEqual(node._peer_scores["peer1"], SCORE_INVALID_TX)

def test_valid_block_increases_score(self):
    node = p2p.P2PNode(on_block_received=lambda blk: True)
    node._read_topic_callback(block_data, peer_id="peer1", is_block=True)
    self.assertEqual(node._peer_scores["peer1"], SCORE_VALID_BLOCK)

def test_invalid_block_decreases_score(self):
    node = p2p.P2PNode(on_block_received=lambda blk: False)
    node._read_topic_callback(block_data, peer_id="peer1", is_block=True)
    self.assertEqual(node._peer_scores["peer1"], SCORE_INVALID_BLOCK)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_valid_tx_increases_score ... -v`
Expected: FAIL — integration not implemented

- [ ] **Step 3: Modify `_read_topic` to pass peer ID and track validation result**

Change callback signature to return bool (True=valid, False=invalid) and pass peer_id:
- In `_read_topic`, get `msg.from_id` as peer_id
- Call callback with `(data, peer_id)` and capture return value
- Update score based on return value and topic type

```python
async def _read_topic(self, ps, subscription, callback) -> None:
    async for msg in subscription:
        log.debug("topic message %r from %r", msg.data[:60], msg.from_id[:8])
        data = decode_line(msg.data)
        if data is None or callback is None:
            continue
        if self._already_seen(bytes(msg.data)):
            continue
        peer_id = str(msg.from_id)
        try:
            is_valid = callback(data, peer_id)  # New signature
            if is_valid:
                if subscription.topic == TOPIC_TX:
                    self._update_score(peer_id, SCORE_VALID_TX)
                elif subscription.topic == TOPIC_BLOCK:
                    self._update_score(peer_id, SCORE_VALID_BLOCK)
            else:
                if subscription.topic == TOPIC_TX:
                    self._update_score(peer_id, SCORE_INVALID_TX)
                elif subscription.topic == TOPIC_BLOCK:
                    self._update_score(peer_id, SCORE_INVALID_BLOCK)
        except Exception:
            log.exception("topic callback failed")
            continue
```

- [ ] **Step 4: Update topic validators to not block forwarding for invalid semantic content**

Validators only check structural validity (keep existing `structural_validator`). Semantic validation (valid/invalid tx/block) happens in callback and affects score only.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_valid_tx_increases_score ... -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): integrate scoring into gossip message handlers"
```

---

### Task 4: Integrate scoring into sync protocol (block fetch quality)

**Files:**
- Modify: `p2p.py` (_fetch_blocks, _ask_status)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `_update_score`, `SCORE_GOOD_SYNC`, `SCORE_BAD_SYNC`
- Produces: Score updates based on sync response quality

- [ ] **Step 1: Write failing tests for sync scoring**

```python
def test_good_sync_response_increases_score(self):
    node = p2p.P2PNode()
    # Simulate successful block fetch
    node._update_score_on_sync("peer1", success=True, blocks_received=10)
    self.assertEqual(node._peer_scores["peer1"], SCORE_GOOD_SYNC)

def test_bad_sync_response_decreases_score(self):
    node = p2p.P2PNode()
    node._update_score_on_sync("peer1", success=False, blocks_received=0)
    self.assertEqual(node._peer_scores["peer1"], SCORE_BAD_SYNC)

def test_empty_sync_response_decreases_score(self):
    node = p2p.P2PNode()
    node._update_score_on_sync("peer1", success=True, blocks_received=0)
    self.assertEqual(node._peer_scores["peer1"], SCORE_BAD_SYNC)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_good_sync_response_increases_score ... -v`
Expected: FAIL — method doesn't exist

- [ ] **Step 3: Add `_update_score_on_sync(peer_id: str, success: bool, blocks_received: int) -> None`**

```python
def _update_score_on_sync(self, peer_id: str, success: bool, blocks_received: int) -> None:
    if success and blocks_received > 0:
        self._update_score(peer_id, SCORE_GOOD_SYNC)
    else:
        self._update_score(peer_id, SCORE_BAD_SYNC)
```

- [ ] **Step 4: Call from `_fetch_blocks` on success/failure**

In `_fetch_blocks`, after the stream loop:
- Count blocks received
- Call `_update_score_on_sync(peer_id, success=True, blocks_received=count)` on normal completion
- Call `_update_score_on_sync(peer_id, success=False, blocks_received=0)` on exception

```python
async def _fetch_blocks(self, host, peer, start: int, count: int) -> None:
    blocks_received = 0
    try:
        stream = await host.new_stream(peer, [SYNC_PROTOCOL])
        # ... existing code ...
        while True:
            # ... existing loop ...
            if msg.get("type") == "block":
                blocks_received += 1
                # ...
            elif msg.get("type") == "done":
                self._update_score_on_sync(str(peer), True, blocks_received)
                return
    except Exception as exc:
        self._update_score_on_sync(str(peer), False, 0)
        raise
    finally:
        # ...
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_good_sync_response_increases_score ... -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): integrate scoring into sync protocol"
```

---

### Task 5: Enforce bans — disconnect and refuse connections to banned peers

**Files:**
- Modify: `p2p.py` (_discovery_loop, _connect_bootstrap_peers, _refresh_peers)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `_is_banned`, `_peer_bans`, `_peer_ban_counts`
- Produces: Banned peers are disconnected and not re-dialed

- [ ] **Step 1: Write failing tests for ban enforcement**

```python
def test_banned_peer_not_dialed_in_discovery(self):
    node = p2p.P2PNode()
    node._peer_bans["badpeer"] = time.monotonic() + 3600
    node._peer_ban_counts["badpeer"] = 1
    # Mock host.get_connected_peers to include badpeer
    # Verify host.connect is NOT called for badpeer

def test_banned_peer_disconnected_on_detection(self):
    node = p2p.P2PNode()
    node._peer_bans["badpeer"] = time.monotonic() + 3600
    node._peer_ban_counts["badpeer"] = 1
    # Mock host with connected peer badpeer
    # Verify host.close_connection is called (or equivalent)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_banned_peer_not_dialed_in_discovery ... -v`
Expected: FAIL — enforcement not implemented

- [ ] **Step 3: Modify `_discovery_loop` to skip banned peers**

```python
async def _discovery_loop(self, host) -> None:
    # ... existing code ...
    while not self._stop.is_set():
        # ... existing discovery ...
        if client is not None:
            peers, _ = await client.discover(NS)
            for info in peers:
                peer_id = str(info.peer_id)
                if peer_id == str(host.get_id()):
                    continue
                if self._is_banned(peer_id):
                    log.debug("[peer-score] Skipping banned peer %s", peer_id)
                    continue
                # ... connect ...
```

- [ ] **Step 4: Modify `_connect_bootstrap_peers` to skip banned peers**

```python
async def _connect_bootstrap_peers(self, host) -> None:
    for addr in self.bootstrap_addrs:
        try:
            info = _peer_info(addr)
            if info is None or info.peer_id == host.get_id():
                continue
            peer_id = str(info.peer_id)
            if self._is_banned(peer_id):
                log.debug("[peer-score] Skipping banned bootstrap peer %s", peer_id)
                continue
            # ... connect ...
```

- [ ] **Step 5: Add periodic ban check in `_refresh_peers` to disconnect banned peers**

```python
def _refresh_peers(self, host) -> None:
    try:
        peers = {str(p) for p in host.get_connected_peers()}
    except Exception:
        return
    with self._lock:
        # Disconnect banned peers
        for peer in list(peers):
            if self._is_banned(peer):
                try:
                    # libp2p doesn't have direct disconnect; let the stream fail naturally
                    # We just don't reconnect them in discovery
                    log.info("[peer-score] Peer %s is banned, will not reconnect", peer)
                except Exception:
                    pass
        self._peers = peers
```

Note: Full disconnect requires libp2p host API; if not available, rely on not re-dialing.

- [ ] **Step 6: Run tests to verify they pass**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_banned_peer_not_dialed_in_discovery ... -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): enforce peer bans in discovery and bootstrap"
```

---

### Task 6: Expose peer scores via get_status() and new get_peer_scores()

**Files:**
- Modify: `p2p.py` (status(), new get_peer_scores())
- Test: `test_p2p_node.py`

**Interfaces:**
- Produces: `status()` includes peer_scores summary; `get_peer_scores()` returns full details

- [ ] **Step 1: Write failing tests for status exposure**

```python
def test_status_includes_peer_scores(self):
    node = p2p.P2PNode()
    node._peer_scores["peer1"] = 100.0
    node._peer_scores["peer2"] = -500.0
    node._peer_bans["peer2"] = time.monotonic() + 3600
    node._peer_ban_counts["peer2"] = 1
    status = node.status()
    self.assertIn("peer_scores", status)
    self.assertEqual(status["peer_scores"]["peer1"], 100.0)
    self.assertEqual(status["peer_scores"]["peer2"], -500.0)

def test_get_peer_scores_returns_full_details(self):
    node = p2p.P2PNode()
    node._peer_scores["peer1"] = 100.0
    node._peer_last_score_update["peer1"] = time.monotonic()
    node._peer_bans["peer2"] = time.monotonic() + 3600
    node._peer_ban_counts["peer2"] = 2
    scores = node.get_peer_scores()
    self.assertIn("peer1", scores)
    self.assertEqual(scores["peer1"]["score"], 100.0)
    self.assertFalse(scores["peer1"]["banned"])
    self.assertTrue(scores["peer2"]["banned"])
    self.assertEqual(scores["peer2"]["ban_count"], 2)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_status_includes_peer_scores ... -v`
Expected: FAIL — methods don't exist

- [ ] **Step 3: Add `get_peer_scores(self) -> dict` method**

```python
def get_peer_scores(self) -> dict:
    with self._lock:
        # Apply decay to all scores before returning
        now = time.monotonic()
        result = {}
        for peer_id, score in self._peer_scores.items():
            # Compute decayed score
            last = self._peer_last_score_update.get(peer_id, now)
            elapsed = now - last
            if elapsed > 0:
                decay_factor = 0.5 ** (elapsed / PEER_SCORE_HALF_LIFE)
                score = score * decay_factor
            result[peer_id] = {
                "score": round(score, 2),
                "banned": self._is_banned(peer_id),
                "ban_count": self._peer_ban_counts.get(peer_id, 0),
                "last_update": last,
            }
        return result
```

- [ ] **Step 4: Update `status()` to include peer_scores summary**

```python
def status(self) -> dict:
    with self._lock:
        peer_scores = {pid: round(score, 2) for pid, score in self._peer_scores.items()}
        return {"peer_id": self._peer_id,
                "addrs": [str(a) for a in self._addrs],
                "peers": sorted(self._peers),
                "peer_scores": peer_scores}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_status_includes_peer_scores ... -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): expose peer scores via status and get_peer_scores"
```

---

### Task 7: Add periodic cleanup of stale peer scores

**Files:**
- Modify: `p2p.py` (add cleanup in _sync_loop or new periodic task)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `_peer_scores`, `_peer_last_score_update`, `_peer_bans`, `_peer_ban_counts`, `_lock`
- Produces: Stale entries (no update for >24h) removed

- [ ] **Step 1: Write failing test for cleanup**

```python
def test_stale_peer_scores_cleaned_up(self):
    node = p2p.P2PNode()
    old_time = time.monotonic() - 86400 * 2  # 2 days ago
    node._peer_scores["oldpeer"] = 100.0
    node._peer_last_score_update["oldpeer"] = old_time
    node._peer_bans["oldpeer"] = old_time  # expired
    node._peer_ban_counts["oldpeer"] = 1
    node._cleanup_stale_scores()
    self.assertNotIn("oldpeer", node._peer_scores)
    self.assertNotIn("oldpeer", node._peer_last_score_update)
    self.assertNotIn("oldpeer", node._peer_bans)
    self.assertNotIn("oldpeer", node._peer_ban_counts)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_stale_peer_scores_cleaned_up -v`
Expected: FAIL — method doesn't exist

- [ ] **Step 3: Add `_cleanup_stale_scores(self) -> None` and call periodically**

```python
def _cleanup_stale_scores(self) -> None:
    with self._lock:
        now = time.monotonic()
        stale_threshold = 86400.0  # 24 hours
        stale_peers = [
            pid for pid, last in self._peer_last_score_update.items()
            if now - last > stale_threshold and not self._is_banned(pid)
        ]
        for pid in stale_peers:
            self._peer_scores.pop(pid, None)
            self._peer_last_score_update.pop(pid, None)
            self._peer_bans.pop(pid, None)
            self._peer_ban_counts.pop(pid, None)
        if stale_peers:
            log.debug("[peer-score] Cleaned up %d stale peer entries", len(stale_peers))
```

Add call in `_sync_loop` (after each sweep) or create a dedicated periodic task in `_serve`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest test_p2p_node.TestPeerScoring.test_stale_peer_scores_cleaned_up -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): add periodic cleanup of stale peer scores"
```

---

### Task 8: Integration tests — full flow with two nodes

**Files:**
- Test: `test_p2p_node.py` (new TestTwoNodesWithScoring class)

**Interfaces:**
- Consumes: start_network_thread, broadcast_transaction, broadcast_block, sync
- Produces: End-to-end verification of scoring

- [ ] **Step 1: Write integration test for valid tx propagation increases score**

```python
def test_valid_tx_propagation_increases_sender_score(self):
    received = []
    a = p2p.start_network_thread(0, lambda tx, pid: True, lambda blk, pid: False,
                                  data_dir=tempfile.mkdtemp(), enable_mdns=False)
    a_addr = a.wait_ready(timeout=20)
    b = p2p.start_network_thread(0, lambda tx, pid: received.append(tx) or True,
                                  lambda blk, pid: False,
                                  data_dir=tempfile.mkdtemp(),
                                  bootstrap_addrs=(a_addr,), enable_mdns=False)
    try:
        b.wait_ready(timeout=20)
        a.broadcast_transaction({"sender": "00", "amount": 1})
        deadline = time.time() + 40
        while time.time() < deadline and not received:
            time.sleep(0.5)
        self.assertTrue(received)
        # Check A's score for B (B validated the tx)
        scores = b.get_peer_scores()
        # B should have positive score from receiving valid tx from A
        peer_a_id = a.status()["peer_id"]
        self.assertGreater(scores.get(peer_a_id, {}).get("score", 0), 0)
    finally:
        p2p.shutdown()
        b.stop()
        a.stop()
```

- [ ] **Step 2: Write integration test for ban on repeated invalid blocks**

```python
def test_repeated_invalid_blocks_triggers_ban(self):
    # Setup node A sending invalid blocks to B
    # B should ban A after threshold
    pass  # Implement similar pattern
```

- [ ] **Step 3: Run integration tests**

Run: `python -m unittest test_p2p_node.TestTwoNodesWithScoring -v`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add test_p2p_node.py
git commit -m "test(p2p): add integration tests for peer scoring"
```

---

### Task 9: Run full test suite and linting

**Files:** All modified files

- [ ] **Step 1: Run all p2p tests**

Run: `python -m unittest test_p2p_node -v`
Expected: All tests PASS

- [ ] **Step 2: Run full test suite**

Run: `python -m unittest discover -s . -p "test_*.py" -v`
Expected: All tests PASS

- [ ] **Step 3: Run linter**

Run: `ruff check .`
Expected: No errors

- [ ] **Step 4: Run type checker**

Run: `mypy`
Expected: No errors

- [ ] **Step 5: Commit final changes**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): peer scoring/ban system (DOC-6)"
```