# Результат вызова в транзакции и разделение Storage/Balance — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Результат исполнения контракта (`status`, `gas_left`, `return_data`) становится частью транзакции в блоке, а Storage контрактов и Balance адресов разводятся по разным пространствам ключей.

**Architecture:** `Transaction` получает три поля после подписи, не покрываемые ей; они входят в `serialize()`, значит и в Merkle-корень, и проверяются переисполнением на каждом узле. Исполнение блока возвращает вычисленные результаты отдельно: при майнинге они вписываются в транзакции до PoW, при приёме блока сверяются с приложенными. В БД два пространства: `storage:<адрес20><ключ32>` и `balance:<адрес20>`.

**Tech Stack:** Python 3.13, Cython (`dvm`), RocksDB (`rocksdict`), unittest, ruff, mypy.

**Spec:** `docs/superpowers/specs/2026-12-05-return-data-and-storage-split-design.md`

## Global Constraints

- Каждый файл начинается с `# SPDX-License-Identifier: GPL-3.0-or-later`.
- `meta:schema` поднимается с 2 до 3; каталоги со схемой < 3 отвергаются (`IncompatibleChain`).
- `MAX_TX_SIZE = 132 * 1024`.
- Поля результата: `status` (1 байт, 0 = успех, 1 = revert/out-of-gas), `gas_left` (8 байт, big-endian), `return_data` (4 байта длины + ≤ 8 байт значения).
- Для `kind` 0 и 1: `status == 0`, `gas_left == gas`, `return_data == b""`.
- Подпись транзакции не покрывает поля результата; `Transaction.hash()` тоже не должен зависеть от них (хеш нужен для дедупликации mempool).
- `Transaction.hash()` = `BLAKE3(unsigned_serialize() + pubkey + signature)`.
- Тесты: `python -m unittest`; линтер `ruff check .`; типы `mypy`.
- Сборка расширения после правок `dvm.pyx`: `cmd /c '"C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat" >nul && python setup.py build_ext --inplace'` (в этой задаче dvm не меняется).

## Review Focus

- Пустой `return_data` от успешного вызова без RETURN не должен выглядеть как упавший вызов — различает `status`.
- Транзакция из mempool при попадании в блок меняет `serialize()`, но не `hash()`; иначе дедупликация и удаление из mempool ломаются.
- Принятый из сети блок с подменённым результатом обязан быть отвергнут, а не «исправлен» молча.
- Контракт, пишущий в хранилище, не должен мочь создать ключ баланса: у хоста нет сырого доступа к общему префиксу.
- `deserialize` должен отвергать усечённый результат, а не читать мусор.

---

### Task 1: Разделить ключи Storage и Balance в `db.py`

**Files:**
- Modify: `db.py`
- Test: `test_chain_core.py` (класс `TestDB`)

**Interfaces:**
- Produces: `db.storage_db_key(address: bytes, key: bytes | int) -> bytes`, `db.balance_db_key(address: bytes) -> bytes`, `db.read_raw(db_key: bytes) -> int`, `db.read_storage(address: bytes, key: bytes | int) -> int`, `db.read_balance(address: bytes) -> int`, `db.write_balance(address: bytes, value: bytes | int) -> None`.

- [ ] **Step 1: Написать падающий тест**

В `test_chain_core.py`, класс `TestDB`:

```python
def test_storage_and_balance_are_separate(self):
    addr = b"\x01" * 20
    db.write_balance(addr, 500)
    self.assertEqual(db.read_balance(addr), 500)
    self.assertEqual(db.read_storage(addr, 0), 0)
    db._open().put(db.storage_db_key(addr, 0), (7).to_bytes(32, "big"))
    self.assertEqual(db.read_storage(addr, 0), 7)
    self.assertEqual(db.read_balance(addr), 500)

def test_storage_key_layout(self):
    addr = b"\x02" * 20
    self.assertEqual(db.storage_db_key(addr, 1), b"storage:" + addr + (1).to_bytes(32, "big"))
    self.assertEqual(db.balance_db_key(addr), b"balance:" + addr)
```

- [ ] **Step 2: Прогнать тесты — должны упасть**

Run: `python -m unittest test_chain_core.TestDB -v`
Expected: FAIL — `AttributeError: module 'db' has no attribute 'write_balance'`.

- [ ] **Step 3: Реализовать API ключей**

В `db.py` рядом с `_storage_key`:

```python
def storage_db_key(address: bytes, key: bytes | int) -> bytes:
    """Storage slot of a contract: storage:<address(20)><key(32)>."""
    return b"storage:" + bytes(address) + _encode(key)


def balance_db_key(address: bytes) -> bytes:
    """Balance of any address: balance:<address(20)>."""
    return b"balance:" + bytes(address)


def read_raw(db_key: bytes) -> int:
    """Read a fully built storage key (no prefix added)."""
    with _lock:
        return _decode(_open().get(bytes(db_key)))


def read_storage(address: bytes, key: bytes | int) -> int:
    return read_raw(storage_db_key(address, key))


def read_balance(address: bytes) -> int:
    return read_raw(balance_db_key(address))


def write_balance(address: bytes, value: bytes | int) -> None:
    with _lock:
        _open().put(balance_db_key(address), _encode(value))
```

`_storage_key`, `readbc`, `writebc`, `readbc_many`, `writebc_many` остаются для тестов и generic-записей; `commit_block` принимает уже полные ключи, поэтому его цикл `for key, value in storage` нужно перевести с `_storage_key(key)` на `bytes(key)`.

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_chain_core.TestDB -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add db.py test_chain_core.py
git commit -m "feat(db): отдельные пространства ключей storage:<addr><key> и balance:<addr>"
```

---

### Task 2: Хост контракта пишет только в Storage

**Files:**
- Modify: `smartcontract.py`
- Test: `test_chain_core.py` (класс `TestContracts`)

**Interfaces:**
- Consumes: `db.storage_db_key`, `db.read_raw` из Task 1.
- Produces: `smartcontract.storage_key(address: bytes, key: int) -> bytes` теперь возвращает `db.storage_db_key(address, key)`; `execute_contract(..., reader)` — `reader` принимает полный ключ БД.

- [ ] **Step 1: Написать падающий тест**

```python
def test_contract_cannot_touch_balances(self):
    # The host only ever builds storage:<addr><key>; a contract's writes
    # must land under its own address and never under balance:<addr>.
    store = {}
    addr, caller = b"\x11" * 20, b"\x22" * 20
    code = sc.assemble(
        sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
        sc.addi(sc.A1, sc.ZERO, 0),
        sc.addi(sc.A2, sc.ZERO, 9),
        sc.ecall(),
        sc.halt(),
    )
    r = sc.execute_contract(code, addr, caller, reader=lambda k: store.get(k, 0))
    self.assertTrue(r.success)
    self.assertEqual(list(r.writes), [db.storage_db_key(addr, 0)])
    self.assertFalse(any(k.startswith(b"balance:") for k in r.writes))

def test_storage_key_is_direct(self):
    self.assertEqual(sc.storage_key(b"\x33" * 20, 5),
                     db.storage_db_key(b"\x33" * 20, 5))
```

- [ ] **Step 2: Прогнать — упадёт**

Run: `python -m unittest test_chain_core.TestContracts -v`
Expected: FAIL — `storage_key` всё ещё считает BLAKE3.

- [ ] **Step 3: Переписать `storage_key` и дефолтный reader**

```python
def storage_key(address: bytes, key: int) -> bytes:
    """On-chain slot for ``key`` of the contract at ``address``."""
    return db.storage_db_key(address, key)
```

В `execute_contract` заменить `reader = db.readbc` на `reader = db.read_raw`.

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_chain_core -v`
Expected: PASS (старые тесты контрактов используют `lambda k: store.get(k, 0)` и не зависят от формы ключа).

- [ ] **Step 5: Коммит**

```bash
git add smartcontract.py test_chain_core.py
git commit -m "feat(smartcontract): ключ хранилища напрямую, без BLAKE3(address||key)"
```

---

### Task 3: Поля результата в `Transaction`

**Files:**
- Modify: `chain.py` (класс `Transaction`, `validate_tx`, `tx_ranges_ok`)
- Test: `test_chain_core.py`

**Interfaces:**
- Produces: `Transaction.status: int`, `Transaction.gas_left: int`, `Transaction.return_data: bytes`; `Transaction.with_result(status, gas_left, return_data) -> Transaction`; `Transaction.result_matches(status, gas_left, return_data) -> bool`.

- [ ] **Step 1: Написать падающий тест**

```python
def test_result_fields_roundtrip(self):
    w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
    tx = chain.Transaction(w.address, b"\x05" * 20, 0, kind=2, gas=1000,
                           data=b"\x01", nonce=0,
                           pubkey=w.public_key).signed(w)
    tx = tx.with_result(1, 400, b"\x00\x00\x00\x00\x00\x00\x00\x07")
    raw = tx.serialize()
    back = chain.Transaction.deserialize(raw)
    self.assertEqual((back.status, back.gas_left, back.return_data),
                     (1, 400, b"\x00\x00\x00\x00\x00\x00\x00\x07"))

def test_result_is_not_signed_and_hash_is_stable(self):
    w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
    tx = chain.Transaction(w.address, b"\x05" * 20, 0, kind=2, gas=1000,
                           data=b"\x01", nonce=0,
                           pubkey=w.public_key).signed(w)
    before = tx.hash()
    tx = tx.with_result(1, 400, b"\x07")
    self.assertTrue(tx.verify())
    self.assertEqual(tx.hash(), before)
```

- [ ] **Step 2: Прогнать — упадёт**

Run: `python -m unittest test_chain_core.TestChain.test_result_fields_roundtrip -v`
Expected: FAIL — `AttributeError: 'Transaction' object has no attribute 'with_result'`.

- [ ] **Step 3: Добавить поля и сериализацию**

Поля датакласса после `signature`: `status: int = 0`, `gas_left: int = 0`, `return_data: bytes = b""`.

`serialize()`:

```python
def serialize(self) -> bytes:
    return (self.unsigned_serialize() + bytes(self.pubkey) + bytes(self.signature)
            + bytes([self.status & 0xFF])
            + int(self.gas_left).to_bytes(8, "big")
            + len(self.return_data).to_bytes(4, "big")
            + bytes(self.return_data))
```

`hash()`:

```python
def hash(self) -> bytes:
    """Identity of the transaction; result fields are not part of it."""
    return BLAKE3(self.unsigned_serialize() + bytes(self.pubkey) + bytes(self.signature))
```

`with_result` возвращает копию с полями результата (через `dataclasses.replace`); `result_matches(status, gas_left, return_data)` сравнивает кортежи.

`deserialize`: после подписи читать `status` (1), `gas_left` (8), `return_data` (4 + N); при нехватке байт — `ValueError("transaction truncated")`. Обновить минимальную проверку длины в начале.

`to_dict`/`from_dict`: добавить `status`, `gas_left`, `return_data` (hex).

`validate_tx`: если `tx.kind != 2`, требовать `status == 0 and gas_left == tx.gas and not return_data`; для всех — `len(return_data) <= 8`, `0 <= gas_left <= tx.gas`. Эти же границы добавить в `tx_ranges_ok` (`0 <= tx.status <= 1`, `0 <= tx.gas_left <= UINT64_MAX`, `len(tx.return_data) <= 8`), иначе `serialize` может бросить на отрицательном `gas_left`.

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_chain_core test_chain_signatures -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): status/gas_left/return_data в транзакции, вне подписи и хеша"
```

---

### Task 4: Исполнение блока возвращает результаты

**Files:**
- Modify: `chain.py` (`_execute_block`, `validate_block`)
- Test: `test_chain_core.py`

**Interfaces:**
- Consumes: `CallResult` из `smartcontract`, поля из Task 3.
- Produces: `_execute_block(block) -> tuple[dict, dict, dict, list[tuple[int, int, bytes]]] | None` — `(storage, code, nonces, results)`; `results[i]` соответствует `block.transactions[i]`.

- [ ] **Step 1: Написать падающий тест**

```python
def test_execute_block_returns_call_results(self):
    code = sc.assemble(          # store then RETURN 7
        sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
        sc.addi(sc.A1, sc.ZERO, 0),
        sc.addi(sc.A2, sc.ZERO, 42),
        sc.ecall(),
        sc.addi(sc.A1, sc.ZERO, 7),
        sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
        sc.ecall(),
        sc.halt(),
    )
    addr = sc.contract_address(code)
    block = chain.Block(transactions=[
        chain.Transaction(b"\x00" * 20, b"\x00" * 20, 0, kind=1, data=code),
        chain.Transaction(b"\x00" * 20, addr, 0, kind=2, gas=100_000, data=b""),
        chain.Transaction(b"\x00" * 20, b"\x09" * 20, 0, kind=0, amount=1),
    ])
    result = chain._execute_block(block)
    self.assertIsNotNone(result)
    results = result[3]
    self.assertEqual(results[1][0], 0)          # status: success
    self.assertEqual(results[1][2], (7).to_bytes(8, "big"))
    self.assertEqual(results[0], (0, 0, b""))   # deploy: no result
```

Примечание: транзакции здесь без подписи, поэтому `validate_tx` их отклонит. Тест должен собирать подписанные транзакции через кошелёк и майнить баланс — ориентироваться на существующий `TestChain.signed_tx`/`fund`.

- [ ] **Step 2: Прогнать — упадёт**

Run: `python -m unittest test_chain_core.TestChain.test_execute_block_returns_call_results -v`
Expected: FAIL — `_execute_block` возвращает 3 элемента.

- [ ] **Step 3: Расширить `_execute_block`**

Для каждой транзакции собирать `results.append((status, gas_left, return_data))`:
- `kind == 2` с найденным байткодом: из `CallResult` — `status = 0 if result.success else 1`, `gas_left = min(tx.gas, MAX_TX_GAS) - result.gas_used`, `return_data = result.return_data`;
- `kind == 2` без байткода (сейчас `continue`): `(1, 0, b"")`;
- иначе `(0, tx.gas, b"")`.

`validate_block` использует длину результата, а не значения (сверка — в Task 5).

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_chain_core -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): _execute_block отдаёт результаты вызовов"
```

---

### Task 5: Вписывать результаты при майнинге и сверять при приёме

**Files:**
- Modify: `chain.py` (`_select_mempool_txs`, `mine_once`, `add_block`, `validate_block`)
- Test: `test_chain_core.py`

**Interfaces:**
- Consumes: `_execute_block` из Task 4, `with_result`/`result_matches` из Task 3.
- Produces: `mine_once` заполняет результаты до PoW; `add_block` отвергает блок при расхождении результатов.

- [ ] **Step 1: Написать падающий тест**

```python
def test_mined_block_carries_call_result(self):
    # deploy + call, then mine: the tx in the block must carry status/
    # gas_left/return_data, and the chain must accept it.
    ...  # использует fund(), signed_tx(kind=1), signed_tx(kind=2)
    block = chain.mine_once(miner=self.w.address)
    call_tx = [t for t in block.transactions if t.kind == 2][0]
    self.assertIn(call_tx.status, (0, 1))
    self.assertLessEqual(call_tx.gas_left, call_tx.gas)

def test_block_with_tampered_result_is_rejected(self):
    block = <блок с kind=2, результат подменён на неверный status>
    self.assertFalse(chain.add_block(block))
```

Подмена: скопировать валидный блок, изменить `status` в транзакции вызова (и пересчитать `merkle_root`/`nonce` через `mine_block`) — тогда валиден только заголовок, а сверка результата обязана отклонить.

- [ ] **Step 2: Прогнать — упадёт**

Run: `python -m unittest test_chain_core.TestChain.test_mined_block_carries_call_result -v`
Expected: FAIL — `status` остаётся 0, но и `test_block_with_tampered_result_is_rejected` падает (блок принимается).

- [ ] **Step 3: Перестроить порядок в `mine_once` и `add_block`**

`mine_once` (внутри `_lock` до PoW): собрать блок → `applied = _execute_block(block)`; если `None` — вернуть `None` → `block.transactions = [tx.with_result(*r) for tx, r in zip(...)]` → `mine_block(block)` (считает Merkle по новому `serialize()`) → после PoW `_commit_block(applied)`.

`add_block`: `_validate_header` → `applied = _execute_block(block)` → сверить `applied[3]` с полями транзакций через `result_matches`; расхождение → `False` → `_commit_block(applied)`.

Вынести коммит в `_commit_block(block, applied)` из текущего тела `add_block` (запись в БД + `blockchain.append` + чистка mempool по `tx.hash()`).

`validate_block` (используется синхронизацией) — тоже сверять результаты, чтобы «валидный» и «принимаемый» не расходились.

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_chain_core test_chain_signatures -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add chain.py test_chain_core.py
git commit -m "feat(chain): результаты вызова вписываются при майнинге и проверяются при приёме"
```

---

### Task 6: Схема 3, лимиты, документация

**Files:**
- Modify: `chain.py` (`SCHEMA`, `MAX_TX_SIZE`), `readme.md`, `AGENTS.md`
- Test: `test_agents_md.py`, `test_chain_core.py`

**Interfaces:**
- Consumes: всё предыдущее.
- Produces: `chain.SCHEMA == 3`, `chain.MAX_TX_SIZE == 132 * 1024`.

- [ ] **Step 1: Написать падающий тест**

```python
def test_schema_is_three(self):
    self.assertEqual(chain.SCHEMA, 3)
    self.assertEqual(chain.MAX_TX_SIZE, 132 * 1024)
```

`test_agents_md.py` проверяет формат данных в `AGENTS.md` — добавить туда новую строку формата транзакции и строку ключей `storage:`/`balance:`.

- [ ] **Step 2: Прогнать — упадёт**

Run: `python -m unittest test_agents_md test_chain_core.TestChain.test_schema_is_three -v`
Expected: FAIL.

- [ ] **Step 3: Обновить константы и тексты**

`SCHEMA = 3`, `MAX_TX_SIZE = 132 * 1024`. В `AGENTS.md` раздел «Формат данных»: транзакция v3 с полями результата; ключи `storage:<20><32>`, `balance:<20>`. В `readme.md` — таблица ключей и описание результата вызова.

- [ ] **Step 4: Полная проверка**

Run: `python -m unittest discover -s . -p "test_*.py" -v && ruff check . && mypy`
Expected: все тесты OK, линтер и mypy чистые.

- [ ] **Step 5: Коммит**

```bash
git add chain.py readme.md AGENTS.md test_agents_md.py test_chain_core.py
git commit -m "feat: схема 3, новые ключи и лимит транзакции в документации"
```
