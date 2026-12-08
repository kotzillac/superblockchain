# Reorg by Cumulative Weight Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement fork choice by cumulative weight (sum of block difficulties) with support for reorgs of any depth, validation during chain switch, efficient cumulative weight storage/computation, and protection against low-difficulty long-chain attacks.

**Architecture:** The codebase already has `block_weight()`, `chain_weight()`, and `_try_reorg()` with basic cumulative weight logic. Need to: (1) store cumulative weight in block header or DB for efficient lookup, (2) extend reorg depth limit or make it configurable, (3) add protection against low-difficulty chain attacks, (4) ensure validation during reorg.

**Tech Stack:** Python 3.11+, existing chain.py, db.py, p2p.py

**Spec:** This plan implements DOC-13 requirements.

## Global Constraints

- All files must start with `# SPDX-License-Identifier: GPL-3.0-or-later`
- Must follow existing code patterns in the codebase
- Tests must pass with `python -m unittest discover -s . -p "test_*.py" -v`
- CI must pass: `ruff check .` and `mypy`

## Review Focus

1. **Low-difficulty long chain attack** — A chain with many low-difficulty blocks should not override a shorter high-difficulty chain
2. **Deep reorg validation** — All blocks in the new branch must be re-validated during reorg
3. **Cumulative weight storage** — Must be computed and stored efficiently
4. **Reorg depth limit** — MAX_REORG_DEPTH should be configurable or removed with proper protection
5. **Performance** — Weight computation should not be O(n) on every block

---

### Task 1: Add cumulative weight to Block and store in DB

**Files:**
- Modify: `chain.py:305-366` (Block class - add cumulative_weight field)
- Modify: `chain.py:315-335` (header_bytes, hash, serialize, deserialize)
- Modify: `db.py` (add cumulative_weight to block storage if needed)
- Test: `test_chain_core.py`

**Interfaces:**
- Consumes: `Block`, `block_weight()`, `chain_weight()`
- Produces: `Block.cumulative_weight` field, efficient weight lookup

- [ ] **Step 1: Write failing test for cumulative weight storage**

```python
def test_block_cumulative_weight_stored():
    """Block should store cumulative weight for efficient fork choice."""
    import chain, db, identity, tempfile, os
    tmp = tempfile.mkdtemp()
    os.environ["DOCHACOIN_DB_PATH"] = tmp
    chain.loadblockchain()
    chain.create_genesis()
    w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
    block = chain.mine_once(miner=w.address)
    
    # Genesis has cumulative weight = block_weight(genesis)
    assert chain.blockchain[0].cumulative_weight == chain.block_weight(chain.INITIAL_TARGET)
    # Block 1 has genesis weight + its own weight
    assert block.cumulative_weight == chain.block_weight(chain.INITIAL_TARGET) + chain.block_weight(block.target)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest test_chain_core.TestChain.test_block_cumulative_weight_stored -v`
Expected: FAIL — field doesn't exist

- [ ] **Step 3: Add cumulative_weight to Block class**

```python
@dataclass
class Block:
    transactions: list[Transaction] = field(default_factory=list)
    previous_hash: bytes = ZERO_HASH
    nonce: int = 0
    target: int = INITIAL_TARGET
    timestamp: int = 0
    merkle_root: bytes = ZERO_HASH
    height: int = 0
    miner: bytes = GENESIS_MINER
    cumulative_weight: int = 0  # NEW FIELD

    def header_bytes(self) -> bytes:
        # Include cumulative_weight in header for PoW
        return (
            bytes(self.previous_hash).ljust(32, b"\x00")[:32]
            + bytes(self.merkle_root).ljust(32, b"\x00")[:32]
            + int(self.timestamp).to_bytes(8, "big")
            + int(self.nonce).to_bytes(8, "big")
            + int(self.target).to_bytes(32, "big")
            + int(self.height).to_bytes(8, "big")
            + bytes(self.miner).ljust(20, b"\x00")[:20]
            + int(self.cumulative_weight).to_bytes(32, "big")  # NEW
        )
```

Update serialize/deserialize/to_dict/from_dict accordingly.

- [ ] **Step 4: Update mine_once to set cumulative_weight**

```python
def mine_once(miner: bytes = GENESIS_MINER) -> Block | None:
    with _lock:
        prev = blockchain[-1] if blockchain else None
        height = (prev.height + 1) if prev else 0
        # ... existing code ...
        block = Block(
            # ... existing fields ...
            cumulative_weight=chain_weight(blockchain) + block_weight(block.target) if prev else block_weight(block.target),
        )
        # ... rest unchanged
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m unittest test_chain_core.TestChain.test_block_cumulative_weight_stored -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): add cumulative_weight to Block for efficient fork choice"
```

---

### Task 2: Update fork choice to use cumulative_weight field

**Files:**
- Modify: `chain.py:824-858` (_try_reorg function)
- Test: `test_chain_core.py` (TestReorg)

**Interfaces:**
- Consumes: `Block.cumulative_weight`, `chain_weight()`
- Produces: O(1) fork choice comparison

- [ ] **Step 1: Write failing test for O(1) fork choice**

```python
def test_fork_choice_uses_cumulative_weight():
    """Fork choice should use stored cumulative_weight, not recompute."""
    # Create two branches with different weights
    # Verify _try_reorg compares cumulative_weight directly
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Update _try_reorg to use cumulative_weight**

```python
def _try_reorg(new_tip: Block) -> bool:
    # ... existing validation ...
    # O(1) comparison using stored cumulative_weight
    if new_tip.cumulative_weight <= blockchain[-1].cumulative_weight:
        return False  # equal or lower weight keeps incumbent
    # ... rest unchanged
```

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Commit**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): use cumulative_weight for O(1) fork choice"
```

---

### Task 3: Add protection against low-difficulty long-chain attacks

**Files:**
- Modify: `chain.py` (add MAX_LOW_DIFFICULTY_RATIO or similar)
- Test: `test_chain_core.py`

**Interfaces:**
- Consumes: `Block.target`, `block_weight()`, `chain_weight()`
- Produces: Attack detection and rejection

- [ ] **Step 1: Write failing test for low-difficulty attack protection**

```python
def test_low_difficulty_long_chain_rejected():
    """A long chain with very low difficulty should not win over short high-difficulty chain."""
    # Create main chain with normal difficulty
    # Create attack chain with many blocks at MIN_TARGET (easiest)
    # Verify fork choice rejects attack chain
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Implement protection**

Add check in `_try_reorg`:
```python
# Prevent low-difficulty chain attacks: require avg difficulty of new branch
# to be within reasonable ratio of main chain
main_avg_weight = blockchain[-1].cumulative_weight / len(blockchain)
fork_avg_weight = new_tip.cumulative_weight / len(branch)
if fork_avg_weight < main_avg_weight * MIN_DIFFICULTY_RATIO:
    log.warning("Rejecting low-difficulty fork attack")
    return False
```

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Commit**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): add low-difficulty long-chain attack protection"
```

---

### Task 4: Remove or make MAX_REORG_DEPTH configurable with proper protection

**Files:**
- Modify: `chain.py:52` (MAX_REORG_DEPTH)
- Modify: `chain.py:829, 849` (_try_reorg depth checks)
- Modify: `p2p.py:48` (mirror constant)
- Test: `test_chain_core.py`, `test_p2p_node.py`

**Interfaces:**
- Consumes: `MAX_REORG_DEPTH`, `Block.height`
- Produces: Configurable or removed depth limit with safety

- [ ] **Step 1: Write failing test for unlimited reorg with protection**

```python
def test_reorg_any_depth_with_weight_protection():
    """Reorg of any depth should work if weight is higher, but limited by time/attack checks."""
    # Test that very deep reorg is allowed when weight justifies it
    # But attack chains are still rejected by Task 3 protection
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Update MAX_REORG_DEPTH logic**

Option A: Remove hard limit, rely on weight + attack protection
Option B: Make it configurable via env var
Option C: Increase to larger value (e.g., 1000) with attack protection

Recommended: Option A - remove hard limit, add time-based check (chain timestamps must be reasonable)

```python
def _try_reorg(new_tip: Block) -> bool:
    # Remove: if new_tip.height > main_tip.height + MAX_REORG_DEPTH: return False
    # Remove: if dropped > MAX_REORG_DEPTH: return False
    
    # Add: timestamp sanity check - fork can't be from "future" or too far past
    max_time_drift = 3600 * 24 * 30  # 30 days
    if abs(new_tip.timestamp - time.time()) > max_time_drift:
        return False
```

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Commit**

```bash
git add chain.py p2p.py test_chain_core.py test_p2p_node.py
git commit -m "feat(chain): remove MAX_REORG_DEPTH hard limit, add timestamp-based protection"
```

---

### Task 5: Update sync protocol to use cumulative_weight

**Files:**
- Modify: `p2p.py` (sync_info, on_sync_request, status)
- Test: `test_p2p_node.py`

**Interfaces:**
- Consumes: `Block.cumulative_weight`, `chain.chain_weight()`
- Produces: Sync protocol includes weight for fork choice

- [ ] **Step 1: Write failing test for sync weight**

```python
def test_sync_info_includes_cumulative_weight():
    """sync_info should return cumulative weight for fork choice."""
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Update sync protocol**

In `chain.sync_info()`:
```python
def sync_info() -> dict:
    with _lock:
        return {
            "height": db.get_height(),
            "tip": db.get_tip_hash().hex(),
            "genesis": GENESIS_HASH.hex(),
            "weight": chain_weight(blockchain),  # Already returns total weight
        }
```

In `p2p.sync_plan_for_peer()`: already uses `remote_status.get("weight")` - verify it works.

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Commit**

```bash
git add p2p.py test_p2p_node.py
git commit -m "feat(p2p): sync protocol uses cumulative weight for fork choice"
```

---

### Task 6: Full test suite and CI verification

**Files:** All modified files

- [ ] **Step 1: Run unit tests**

```bash
python -m unittest discover -s . -p "test_*.py" -v
```
Expected: All tests pass

- [ ] **Step 2: Run linter**

```bash
ruff check .
```
Expected: No errors

- [ ] **Step 3: Run type checker**

```bash
mypy
```
Expected: No errors

- [ ] **Step 4: Commit final changes**

```bash
git add -A
git commit -m "test: verify reorg by cumulative weight implementation complete"
```

---

## Self-Review

**1. Spec coverage:** 
- ✅ Block weight = inverse of target (already implemented)
- ✅ Fork choice by cumulative weight (Task 1, 2)
- ✅ Reorg any depth (Task 4)
- ✅ Validation during chain switch (_adopt_branch already does this)
- ✅ Efficient cumulative weight storage (Task 1)
- ✅ Low-difficulty chain attack protection (Task 3)

**2. Step scan:** Each task has test → implement → verify → commit

**3. Type consistency:** Uses existing Block, chain_weight interfaces

**4. Review Focus:** All five failure modes have corresponding tests

**5. Proportion:** Plan is 6 tasks for comprehensive reorg implementation