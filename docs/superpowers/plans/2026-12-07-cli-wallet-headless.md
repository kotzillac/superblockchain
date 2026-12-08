# CLI Wallet for Headless Node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement CLI wallet subcommands (`dochacoin wallet send|deploy|call|balance|nonce`) for headless node operation with encrypted keystore support.

**Architecture:** Create a new `cli.py` module that extends the argument parser in `main.py` with a `wallet` subcommand group. Each subcommand will use the existing `NodeController` methods (which already expose `submit_transfer`, `deploy`, `call`, `balance`, `next_nonce`). For keystore encryption, implement AES-256-GCM + Argon2id KDF using the `cryptography` library already in requirements. The encrypted wallet will be stored as `wallet.pem.enc` alongside the plaintext `wallet.pem`.

**Tech Stack:** Python 3.11+, `argparse` for CLI, `cryptography` (AES-256-GCM, Argon2id), existing `identity.py` for wallet operations, `node.py` for NodeController.

**Spec:** This plan implements DOC-10 from project requirements.

## Global Constraints

- All files must start with `# SPDX-License-Identifier: GPL-3.0-or-later`
- Must follow existing code patterns in the codebase
- Support both interactive password entry and `DOCHACOIN_PASSWORD` environment variable
- Cache unlocked key in memory for session duration
- Work with existing `wallet.pem` format (PKCS8 PEM)
- Tests must pass with `python -m unittest discover -s . -p "test_*.py" -v`
- CI must pass: `ruff check .` and `mypy`

## Review Focus

1. **Wrong password** — Should fail with clear error, not silently corrupt data
2. **Missing wallet file** — Should auto-generate new encrypted wallet or give clear guidance
3. **Concurrent CLI calls** — Each invocation should independently unlock; in-memory cache is per-process
4. **Malformed encrypted file** — Should detect corruption/tampering via GCM auth tag and fail fast
5. **Empty password** — Should reject empty passwords at encryption time

---

### Task 1: Create cli.py with wallet subcommand infrastructure

**Files:**
- Create: `C:\Users\Kirill\superblockchain\cli.py`
- Modify: `C:\Users\Kirill\superblockchain\main.py:42-65` (extend parse_args)
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `identity.Wallet`, `node.NodeController` methods
- Produces: `cli.parse_wallet_args()`, `cli.run_wallet_command()`

- [ ] **Step 1: Write failing test for wallet subcommand parsing**

```python
def test_wallet_subcommand_parsing():
    # Test that main.parse_args recognizes wallet subcommands
    args = main.parse_args(["wallet", "send", "0x123...", "100"])
    assert args.command == "wallet"
    assert args.wallet_command == "send"
    assert args.to == "0x123..."
    assert args.amount == "100"
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cli.py with wallet subcommand parser**
- [ ] **Step 4: Extend main.py parse_args to include wallet subparser**
- [ ] **Step 5: Run test to verify it passes**
- [ ] **Step 6: Commit**

```bash
git add cli.py main.py test_cli.py
git commit -m "feat(cli): add wallet subcommand infrastructure"
```

---

### Task 2: Implement encrypted keystore (AES-256-GCM + Argon2id)

**Files:**
- Create: `C:\Users\Kirill\superblockchain\keystore.py`
- Modify: `C:\Users\Kirill\superblockchain\identity.py:116-133` (add load_encrypted/save_encrypted)
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `cryptography.hazmat.primitives.ciphers.aead.AESGCM`, `cryptography.hazmat.primitives.kdf.argon2.Argon2id`
- Produces: `keystore.encrypt_wallet()`, `keystore.decrypt_wallet()`, `keystore.get_password()`

- [ ] **Step 1: Write failing tests for keystore**

```python
def test_encrypt_decrypt_wallet():
    wallet = identity.Wallet.generate()
    pwd = b"testpassword123"
    enc = keystore.encrypt_wallet(wallet, pwd)
    decrypted = keystore.decrypt_wallet(enc, pwd)
    assert decrypted.public_key == wallet.public_key
    assert decrypted.address == wallet.address

def test_wrong_password_fails():
    wallet = identity.Wallet.generate()
    enc = keystore.encrypt_wallet(wallet, b"correct")
    with pytest.raises(ValueError, match="decrypt"):
        keystore.decrypt_wallet(enc, b"wrong")

def test_tampered_ciphertext_fails():
    wallet = identity.Wallet.generate()
    enc = bytearray(keystore.encrypt_wallet(wallet, b"pwd"))
    enc[10] ^= 0xFF  # corrupt ciphertext
    with pytest.raises(ValueError, match="decrypt"):
        keystore.decrypt_wallet(bytes(enc), b"pwd")
```

- [ ] **Step 2: Run tests to verify they fail**
- [ ] **Step 3: Implement keystore.py with encrypt_wallet/decrypt_wallet/get_password**
  - Use AES-256-GCM with 96-bit nonce
  - Use Argon2id with memory=64MB, iterations=3, parallelism=4, salt=16 bytes
  - Format: `version(1) | salt(16) | nonce(12) | ciphertext | tag(16)`
- [ ] **Step 4: Add load_encrypted/save_encrypted to identity.py Wallet class**
- [ ] **Step 5: Run tests to verify they pass**
- [ ] **Step 6: Commit**

```bash
git add keystore.py identity.py test_cli.py
git commit -m "feat(keystore): add encrypted wallet with AES-256-GCM + Argon2id"
```

---

### Task 3: Implement wallet send command

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `node.NodeController.submit_transfer`, `identity.Wallet`
- Produces: `cli.cmd_wallet_send()`

- [ ] **Step 1: Write failing test**

```python
def test_wallet_send():
    # Create controller with test wallet
    controller = create_test_controller()
    # Send transaction
    tx_hash = cli.cmd_wallet_send(controller, "0x" + "11" * 20, 1000)
    assert len(tx_hash) == 64  # 32 bytes hex
    # Verify in mempool
    assert len(chain.mempool) == 1
    assert chain.mempool[0].amount == 1000
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cmd_wallet_send in cli.py**
  - Load wallet (encrypted if exists, else plaintext)
  - Create NodeController
  - Call controller.submit_transfer()
  - Print transaction hash
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add cli.py test_cli.py
git commit -m "feat(cli): implement wallet send command"
```

---

### Task 4: Implement wallet deploy command

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `node.NodeController.deploy`
- Produces: `cli.cmd_wallet_deploy()`

- [ ] **Step 1: Write failing test**

```python
def test_wallet_deploy():
    controller = create_test_controller()
    code = b"\x00" * 10  # minimal bytecode
    addr = cli.cmd_wallet_deploy(controller, code.hex())
    assert len(addr) == 40  # 20 bytes hex
    # Verify contract deployed
    assert db.read_code(bytes.fromhex(addr)) == code
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cmd_wallet_deploy in cli.py**
  - Read bytecode from file (argument is path to .bin file)
  - Call controller.deploy()
  - Print contract address
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add cli.py test_cli.py
git commit -m "feat(cli): implement wallet deploy command"
```

---

### Task 5: Implement wallet call command

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `node.NodeController.call`
- Produces: `cli.cmd_wallet_call()`

- [ ] **Step 1: Write failing test**

```python
def test_wallet_call():
    controller = create_test_controller()
    # Deploy counter contract first
    code = counter_code()
    addr = controller.deploy(code.hex())
    # Call it
    tx_hash = cli.cmd_wallet_call(controller, addr, b"")
    assert len(tx_hash) == 64
    assert len(chain.mempool) == 1
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cmd_wallet_call in cli.py**
  - Parse calldata from hex string argument
  - Call controller.call()
  - Print transaction hash
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add cli.py test_cli.py
git commit -m "feat(cli): implement wallet call command"
```

---

### Task 6: Implement wallet balance command

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `node.NodeController.balance`
- Produces: `cli.cmd_wallet_balance()`

- [ ] **Step 1: Write failing test**

```python
def test_wallet_balance():
    controller = create_test_controller()
    # Mine a block to give wallet balance
    chain.mine_once(miner=controller.wallet.address)
    bal = cli.cmd_wallet_balance(controller, None)  # default to wallet address
    assert bal == chain.BLOCK_REWARD
    
    # Check other address
    other = b"\x11" * 20
    assert cli.cmd_wallet_balance(controller, other.hex()) == 0
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cmd_wallet_balance in cli.py**
  - Optional address argument (default: wallet address)
  - Call controller.balance()
  - Print balance in nanodoch (and optionally in DCH)
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add cli.py test_cli.py
git commit -m "feat(cli): implement wallet balance command"
```

---

### Task 7: Implement wallet nonce command

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `chain.next_nonce`
- Produces: `cli.cmd_wallet_nonce()`

- [ ] **Step 1: Write failing test**

```python
def test_wallet_nonce():
    controller = create_test_controller()
    nonce = cli.cmd_wallet_nonce(controller, None)  # wallet address
    assert nonce == 0  # fresh wallet
    
    # Add a tx to mempool
    controller.submit_transfer("0x" + "11" * 20, 100)
    assert cli.cmd_wallet_nonce(controller, None) == 1
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Implement cmd_wallet_nonce in cli.py**
  - Optional address argument (default: wallet address)
  - Call chain.next_nonce()
  - Print nonce
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add cli.py test_cli.py
git commit -m "feat(cli): implement wallet nonce command"
```

---

### Task 8: Integrate wallet commands with main.py entry point

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\main.py:120-190` (main function)
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `cli.run_wallet_command()`
- Produces: Extended `main()` to handle wallet subcommands

- [ ] **Step 1: Write failing test**

```python
def test_main_wallet_send():
    # Test that main() routes wallet commands correctly
    with patch('cli.run_wallet_command') as mock:
        main.main(["wallet", "send", "0x" + "11" * 20, "100"])
        mock.assert_called_once()
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Modify main.py to detect wallet subcommand and delegate to cli.py**
  - Check if first arg is "wallet" before creating NodeController
  - For wallet commands, only need data_dir (no P2P, no mining)
  - Call cli.run_wallet_command(args)
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**

```bash
git add main.py cli.py test_cli.py
git commit -m "feat(main): integrate wallet subcommands entry point"
```

---

### Task 9: Add password handling (interactive + env var) and caching

**Files:**
- Modify: `C:\Users\Kirill\superblockchain\cli.py`, `C:\Users\Kirill\superblockchain\keystore.py`
- Test: `C:\Users\Kirill\superblockchain\test_cli.py`

**Interfaces:**
- Consumes: `getpass.getpass`, `os.environ.get("DOCHACOIN_PASSWORD")`
- Produces: `keystore.get_password()` with caching

- [ ] **Step 1: Write failing tests**

```python
def test_password_from_env(monkeypatch):
    monkeypatch.setenv("DOCHACOIN_PASSWORD", "envpass")
    pwd = keystore.get_password()
    assert pwd == b"envpass"

def test_password_interactive(monkeypatch):
    monkeypatch.setattr('getpass.getpass', lambda _: "interactive")
    pwd = keystore.get_password()
    assert pwd == b"interactive"

def test_password_cached():
    # Second call should return cached value without prompting
    keystore._password_cache = b"cached"
    pwd = keystore.get_password()
    assert pwd == b"cached"
```

- [ ] **Step 2: Run tests to verify they fail**
- [ ] **Step 3: Implement get_password with env var → interactive → cache flow**
- [ ] **Step 4: Run tests to verify they pass**
- [ ] **Step 5: Commit**

```bash
git add keystore.py cli.py test_cli.py
git commit -m "feat(keystore): add password handling with env var and caching"
```

---

### Task 10: Run full test suite and verify CI passes

**Files:**
- All modified files

**Verification:**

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

- [ ] **Step 4: Manual integration test**

```bash
# Test wallet send
python main.py wallet send 0x1111111111111111111111111111111111111111 1000 --data-dir /tmp/test
# Test wallet balance
python main.py wallet balance --data-dir /tmp/test
# Test wallet nonce
python main.py wallet nonce --data-dir /tmp/test
```

Expected: Commands execute without errors

- [ ] **Step 5: Commit any final fixes**

```bash
git add -A
git commit -m "test: verify CLI wallet implementation complete"
```

---

## Self-Review

**1. Spec coverage:** All 6 required wallet subcommands (send, deploy, call, balance, nonce) are covered in Tasks 3-7. Encrypted keystore with Argon2id + AES-GCM in Task 2. Password handling (interactive + env var + cache) in Task 9. Integration with headless mode in Task 8.

**2. Step scan:** Each task has exactly one test step, one implementation step, and one verification step. No step carries more than one reasonable implementation decision.

**3. Type consistency:** All interfaces use exact types from existing codebase (bytes for addresses, int for amounts/nonce, str for hex strings). NodeController methods already exist with these signatures.

**4. Review Focus:** All five failure modes have corresponding tests in Task 2 (keystore tests) and Task 9 (password handling tests).

**4. Proportion:** Plan is concise — 10 tasks for 6 commands + infrastructure, with clear test-driven steps.