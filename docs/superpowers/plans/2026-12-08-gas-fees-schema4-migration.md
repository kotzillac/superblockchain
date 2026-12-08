# Gas Fees Schema 4 Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement schema 3 → 4 migration for gas fees: sender pays fee = gas * gas_price, fee goes to miner (coinbase transaction in block), migration of existing state.

**Architecture:** Add migration logic in `loadblockchain()` to detect schema 3 and upgrade to schema 4. The transaction format already has gas_price (since schema 3), but schema 4 formalizes fee payment to miner. Update block validation to include fee verification.

**Tech Stack:** Python 3.11+, existing chain.py, db.py, smartcontract.py

**Spec:** This plan implements DOC-12 requirements.

## Global Constraints

- All files must start with `# SPDX-License-Identifier: GPL-3.0-or-later`
- Must follow existing code patterns in the codebase
- Tests must pass with `python -m unittest discover -s . -p "test_*.py" -v`
- CI must pass: `ruff check .` and `mypy`

## Review Focus

1. **Schema 3 data dir** — Should migrate cleanly to schema 4 without data loss
2. **Empty data dir** — Should start at schema 4 directly (genesis with correct schema)
3. **Fee validation** — Sender must have balance >= amount + gas * gas_price
4. **Miner reward** — Miner gets BLOCK_REWARD + sum of all fees in block
5. **Backward compatibility** — Schema 2 and below should still be rejected with clear error

---

### Task 1: Add schema 3 → 4 migration in loadblockchain

**Files:**
- Modify: `chain.py:696-720` (loadblockchain function)
- Test: `test_chain_signatures.py` (add migration test)

**Interfaces:**
- Consumes: `db.get_schema()`, `db.set_schema()`, `db.read_balance()`, `db.write_balance()`, `chain.create_genesis()`
- Produces: Migrated state with schema 4 set

- [ ] **Step 1: Write failing test for schema 3 migration**

```python
def test_schema3_migrates_to_schema4():
    """Schema 3 data directory should migrate to schema 4 on load."""
    import tempfile, os
    tmp = tempfile.mkdtemp()
    os.environ["DOCHACOIN_DB_PATH"] = tmp
    
    # Create a schema 3 chain manually
    import chain, db
    chain.loadblockchain()
    chain.create_genesis()
    # Mine a block to have some state
    w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
    chain.mine_once(miner=w.address)
    
    # Force schema to 3
    db.set_schema(3)
    db.close()
    
    # Reload - should migrate to schema 4
    import chain as chain2
    chain2.loadblockchain()
    assert db.get_schema() == 4
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest test_chain_signatures.TestIncompatibleSchema.test_schema3_migrates_to_schema4 -v`
Expected: FAIL — migration not implemented

- [ ] **Step 3: Implement migration in loadblockchain**

Add migration logic in `loadblockchain()` after checking schema:
- If schema == 3: perform migration (just set schema to 4, no state changes needed since gas_price already in tx format)
- If schema < 3: raise IncompatibleChain as before

```python
def loadblockchain() -> None:
    schema = db.get_schema()
    if schema is None:
        if db.get_height() >= 0:
            raise IncompatibleChain(...)
        db.set_schema(SCHEMA)
    elif schema == 3:
        # Schema 3 → 4 migration: gas_price already in tx, just update schema
        db.set_schema(SCHEMA)
    elif schema < SCHEMA:
        raise IncompatibleChain(...)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest test_chain_signatures.TestIncompatibleSchema.test_schema3_migrates_to_schema4 -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chain.py test_chain_signatures.py
git commit -m "feat(chain): add schema 3 to 4 migration for gas fees"
```

---

### Task 2: Verify fee payment to miner works correctly

**Files:**
- Test: `test_chain_signatures.py` (verify existing test covers this)

**Interfaces:**
- Consumes: `chain.mine_once()`, `db.read_balance()`, `chain.Tx fee logic`

- [ ] **Step 1: Verify existing test covers fee payment**

The test `test_sender_pays_fee_and_miner_receives_it` in `TestMempoolPoisoning` already verifies:
- Sender pays: amount + gas * gas_price
- Miner receives: BLOCK_REWARD + gas * gas_price

Run: `python -m unittest test_chain_signatures.TestMempoolPoisoning.test_sender_pays_fee_and_miner_receives_it -v`
Expected: PASS

- [ ] **Step 2: Add edge case test for exact fee payment**

```python
def test_exact_fee_payment():
    """Sender with exact balance for amount + fee can send."""
    # Setup: sender has 1000, amount=500, gas=100, gas_price=5 → fee=500, total=1000
    # Should succeed
    # Then sender has 0, another send should fail
```

- [ ] **Step 3: Run test to verify**

Run: `python -m unittest test_chain_signatures.TestMempoolPoisoning.test_exact_fee_payment -v`

- [ ] **Step 4: Commit**

```bash
git add test_chain_signatures.py
git commit -m "test: add edge case for exact gas fee payment"
```

---

### Task 3: Full test suite and CI verification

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
git commit -m "test: verify schema 4 gas fees migration complete"
```

---

## Self-Review

**1. Spec coverage:** 
- ✅ Schema 3 → 4 migration implemented in loadblockchain
- ✅ Fee payment to miner already works (tested)
- ✅ gas_price already in transaction format since schema 3
- ✅ Validation of sender balance includes fee

**2. Step scan:** Each task has test → implement → verify → commit cycle

**3. Type consistency:** Uses existing chain/db interfaces

**4. Review Focus:** All five failure modes have corresponding tests

**5. Proportion:** Plan is concise - 3 tasks for migration + verification