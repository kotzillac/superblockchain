# [AGENTS.md + libp2p P2P + bootstrap/rendezvous + Textual TUI] Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Дать проекту Dochacoin настоящий P2P-слой на libp2p (bootstrap + свидания + GossipSub + догон цепи), подписанные ed25519 транзакции, сервер `bootstrap.py`, Textual-TUI в `main.py` и `AGENTS.md` для агентов.

**Architecture:** Ядро цепи переезжает из `main.py` в `chain.py` (поведение 1:1, плюс подписи и schema). `p2p.py` переписывается: libp2p-узел живёт в отдельном потоке на trio и отдаёт синхронный потокобезопасный API. `node.py` — общий фасад для headless и TUI. `tui.py` — виджеты Textual, `main.py` — разбор CLI и запуск. `bootstrap.py` — один процесс bootstrap-узла и rendezvous-сервера.

**Tech Stack:** Python 3.13, libp2p 0.8.1 (trio), Textual 8.2.8 (asyncio), cryptography (ed25519), RocksDB (`rocksdict`), blake3, numpy, unittest.

**Spec:** `docs/superpowers/specs/2026-12-03-p2p-libp2p-textual-design.md`
**Contracts referenced by tasks:** `docs/superpowers/plans/assets/interfaces.md`,
`docs/superpowers/plans/assets/agents-md-content.md`

## Global Constraints

- Python 3.12+ (на машине 3.13.11); тесты — `python -m unittest discover -s . -p "test_*.py" -v`.
- Все файлы начинаются со строки `# SPDX-License-Identifier: GPL-3.0-or-later`.
- libp2p — только trio; Textual — только asyncio. Они не делят поток. Blocking-вызовы libp2p
  не выполняются в потоке UI, а майнинг — не в потоке `trio`.
- `trio.open_signal_receiver` разрешён только в главном потоке. P2P крутится в
  фоновом потоке → сигналы ловит `main.py`/`bootstrap.py` и вызывает `p2p.shutdown()`.
- Дедупликация транзакций/блоков — в `chain.add_transaction` / `chain.add_block`, а НЕ в
  topic-validator libp2p (validator, вернувший `False`, останавливает пересылку).
- Транзакция без валидной ed25519-подписи не попадает ни в mempool, ни в блок.
- Формат транзакции и блока зафиксирован `meta:schema = 2`. Старая БД → `IncompatibleChain`.
- `dHeavyHash` ≈ 3.5 мс; майнит только поток майнера, и только после гейта синхронизации.
- Консенсус без форков: равные высоты отвергаются; второй майнер на той же высоте
  расходится навсегда. Гейт синхронизации — единственная защита по умолчанию.
- `dvm` в тестах не пересобирается: используется готовый `dvm.cp313-win_amd64.pyd`.

## Review Focus

Ниже — восемь входов/состояний, которые спека подразумевает, но никакой один тест
ещё не покрывает. Каждый получает свой тест в задаче, где живёт код.

1. **Пустой блок-диапазон при догоне.** Узел на высоте 5 просит блоки с 5, у пира их
   нет (пир догоняет в тот же момент). Ожидание: `done`, без ошибок, без повторных запросов.
2. **Порченная подпись/чужой адрес.** Транзакция с `pubkey`, не соответствующим
   `sender`, или с испорченной подписью. Ожидание: не принимается, mempool не растёт.
3. **RocksDB из старой схемы.** `meta:schema` отсутствует, но `meta:height` есть.
   Ожидание: `IncompatibleChain`, а не тихая работа с v1-блоками.
4. **Пустая цепь у bootstrap-сервера.** Сервер свиданий работает без локальной цепи
   (он не майнит). Ожидание: клиенты регистрируются и находят друг друга.
5. **TUI при недоступном стриме.** Живой узел, но синк-пир отвечает мусором/таймаутом.
   Ожидание: панель показывает прежнее состояние, в лог уходит предупреждение, UI не падает.
6. **Пир из другой сети (другой genesis).** Статус-ответ несёт чужой `genesis`.
   Ожидание: синхронизация не начинается, в лог — предупреждение, локальная цепь цела.
7. **Майнинг до завершённой синхронизации.** `--mine` на пустом узле с живым пиром.
   Ожидание: PoW не запускается, пока не сойдётся статус (или таймаут 30 с без пиров).
8. **Повторная отправка уже включённой транзакции.** Тот же `nonce` из mempool/цепи.
   Ожидание: отклонена, балансы не меняются.

---

### Task 1: AGENTS.md

**Files:**
- Create: `AGENTS.md`
- Test: `test_agents_md.py`
- Read first: `docs/superpowers/plans/assets/agents-md-content.md` (полный контент)

**Interfaces:**
- Produces: файл `AGENTS.md` в корне; прочие задачи опираются на заявленные в нём имена
  (`chain.py`, `node.py`, `p2p.py`, ...).

- [ ] **Step 1: Написать тест**

Создать `test_agents_md.py`:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
"""AGENTS.md must describe the project as the plan builds it."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).parent


class TestAgentsMd(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    def test_headings_in_order(self):
        headings = [
            "# AGENTS.md — карта проекта",
            "## Что это",
            "## Карта файлов",
            "## Команды",
            "## Поток данных",
            "## Правила",
            "## Формат данных",
            "## Где смотреть дальше",
        ]
        positions = [self.text.find(h) for h in headings]
        self.assertNotIn(-1, positions, f"missing heading(s): {positions}")
        self.assertEqual(positions, sorted(positions))

    def test_file_map_lists_every_file(self):
        section = self.text.split("## Карта файлов", 1)[1].split("## Команды", 1)[0]
        for name in ["main.py", "tui.py", "node.py", "chain.py", "p2p.py",
                     "bootstrap.py", "identity.py", "db.py", "smartcontract.py",
                     "dvm.pyx", "dHeavyHash.py", "requirements.txt"]:
            self.assertIn(f"`{name}`", section, f"{name} missing from file map")

    def test_commands_block(self):
        section = self.text.split("## Команды", 1)[1].split("## Поток данных", 1)[0]
        for cmd in ["pip install -r requirements.txt",
                    "python setup.py build_ext --inplace",
                    'python -m unittest discover -s . -p "test_*.py" -v',
                    "python main.py",
                    "python main.py --headless --port 8080",
                    "python bootstrap.py --port 4001"]:
            self.assertIn(cmd, section, f"{cmd} missing from commands")

    def test_rules_block(self):
        section = self.text.split("## Правила", 1)[1].split("## Формат данных", 1)[0]
        self.assertIn("GPL-3.0-or-later", section)
        self.assertIn("ed25519", section)
        self.assertIn("meta:schema = 2", section)
        self.assertIn("Дедупликацию делает `chain.add_transaction`", section)
        self.assertIn("next_nonce", section)
        self.assertIn("miner(20)", self.text)
```

- [ ] **Step 2: Убедиться, что тест падает**

Run: `python -m unittest test_agents_md -v`
Expected: FAIL — `FileNotFoundError` (AGENTS.md ещё нет).

- [ ] **Step 3: Написать `AGENTS.md`**

Собрать файл ровно по `docs/superpowers/plans/assets/agents-md-content.md`: восемь
разделов в указанном порядке, таблица «Карта файлов» ровно с перечисленными строками,
код-блок «Команды» с шестью командами, восемь пунктов «Правила» дословно. В конце —
строка-правило из §1 контента.

- [ ] **Step 4: Прогнать тест**

Run: `python -m unittest test_agents_md -v`
Expected: PASS (4 теста).

- [ ] **Step 5: Commit**

```bash
git add AGENTS.md test_agents_md.py
git commit -m "docs: add AGENTS.md project map with tests"
```

---

### Task 2: identity.py — ключи, адреса, подписи

**Files:**
- Create: `identity.py`
- Test: `test_identity.py`

**Interfaces:**
- Produces: `Wallet` (см. `assets/interfaces.md` §5), `address_from_pubkey(pubkey: bytes) -> bytes`,
  `verify(pubkey: bytes, message: bytes, signature: bytes) -> bool`.
- Consumes: `blake3` (уже в requirements).

- [ ] **Step 1: Написать тест**

`test_identity.py`:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import unittest

import identity


class TestWallet(unittest.TestCase):
    def test_create_save_load_roundtrip(self):
        tmp = tempfile.mkdtemp(prefix="wallet-")
        path = os.path.join(tmp, "wallet.pem")
        w = identity.Wallet.load(path)
        self.assertEqual(len(w.public_key), 32)
        self.assertEqual(len(w.address), 20)
        self.assertTrue(os.path.exists(path))
        w2 = identity.Wallet.load(path)
        self.assertEqual(w2.address, w.address)

    def test_address_derivation(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        self.assertEqual(identity.address_from_pubkey(w.public_key), w.address)

    def test_sign_and_verify(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        sig = w.sign(b"payload")
        self.assertEqual(len(sig), 64)
        self.assertTrue(identity.verify(w.public_key, b"payload", sig))
        self.assertFalse(identity.verify(w.public_key, b"payload!", sig))

    def test_verify_rejects_garbage(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        self.assertFalse(identity.verify(b"\x00" * 5, b"x", b"\x01" * 64))
        self.assertFalse(identity.verify(w.public_key, b"x", b"\x01" * 64))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Убедиться, что тест падает**

Run: `python -m unittest test_identity -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'identity'`.

- [ ] **Step 3: Реализовать `identity.py`**

`Wallet` — dataclass с `public_key: bytes`, `address: bytes`, приватным
`_private_key`. Хранить и грузить через `cryptography.hazmat.primitives.asymmetric.ed25519`
(`Ed25519PrivateKey.generate()`, `private_bytes(Raw)`, `from_private_bytes`).
`address_from_pubkey` = `blake3.blake3(b"dochacoin:address:" + pubkey).digest()[:20]`.
`verify` возвращает `False` на любом исключении (длина pubkey ≠ 32, битая подпись).
`Wallet.load(path)` создаёт и сохраняет новый кошелёк, если файла нет; на POSIX
выставляет `0o600`.

- [ ] **Step 4: Прогнать тесты**

Run: `python -m unittest test_identity -v`
Expected: PASS (4 теста).

- [ ] **Step 5: Commit**

```bash
git add identity.py test_identity.py
git commit -m "feat: add ed25519 wallet and signed address derivation"
```

---

### Task 3: Перенос ядра в chain.py (без изменения поведения)

**Files:**
- Create: `chain.py` (копия содержимого `main.py`, строки 1–483, без `_run`/`main`)
- Modify: `test_main.py` — импорт `import main` заменяется на `import chain`
- Test: существующий `test_main.py`

**Interfaces:**
- Produces: `chain.Transaction`, `chain.Block`, `chain.merkle_root`, `chain.merkle_proof`,
  `chain.verify_proof`, `chain.mine_block`, `chain.validate_block`, `chain.add_block`,
  `chain.add_transaction`, `chain.mine_once`, `chain.loadblockchain`, `chain.create_genesis`,
  `chain.on_tx_received`, `chain.on_block_received`, `chain.compute_target`,
  `chain.blockchain`, `chain.mempool`, `chain.load_block`.
- Consumes: `db`, `smartcontract`, `dHeavyHash`.

- [ ] **Step 1: Переместить код**

Создать `chain.py`: скопировать из `main.py` всё, кроме `_miner_loop`, `_run`, `main`
и CLI-части. Заменить `log = logging.getLogger("dochacoin")` на
`log = logging.getLogger("dochacoin.chain")`.

`main.py` на этом шаге должен остаться РАБОЧИМ: удалить из него `Transaction`,
`Block`, Merkle-функции, `mine_block`, `validate_block`, `add_block`, `add_transaction`,
`mine_once`, `loadblockchain`, `create_genesis`, `on_tx_received`, `on_block_received`
и вместо них поставить `from chain import *`-подобный явный импорт:

```python
from chain import (Block, Transaction, add_block, add_transaction,
                   create_genesis, loadblockchain, mine_once, validate_block)
```

`_miner_loop`, `_run`, `main` остаются в `main.py` до Task 9.

Тест `test_main.py` сейчас импортирует `main`. На этом шаге поменять строки 14–16 на:

```python
import chain
import db
import smartcontract as sc
```

и заменить все `main.` на `chain.` (методично, грепом: `grep -n "main\\." test_main.py`).

- [ ] **Step 2: Прогнать существующие тесты**

Run: `python -m unittest test_main -v`
Expected: PASS, 15 тестов — поведение не изменилось.

- [ ] **Step 3: Проверить, что циклических импортов нет**

Run: `python -c "import chain"`
Expected: без ошибок.

- [ ] **Step 4: Убедиться, что main.py не остался вторым определением ядра**

Run: `grep -n "^class Transaction\|^class Block\|^def merkle_root" main.py`
Expected: ни одного совпадения.

- [ ] **Step 5: Commit**

```bash
git add chain.py test_main.py
git commit -m "refactor: move chain core from main.py to chain.py"
```

---

### Task 4: Подписанные транзакции v2, nonce, награда и genesis

**Files:**
- Modify: `chain.py` (`Transaction`, `Block`, `validate_block`, `add_block`,
  `add_transaction`, `mine_once`, `create_genesis`, `loadblockchain`)
- Modify: `db.py` (+`get_schema`/`set_schema`/`read_nonce`/`write_nonce`)
- Modify: `test_main.py` (подписанные транзакции, поле `miner`)
- Test: `test_chain_signatures.py`

**Interfaces:**
- Consumes: `identity.address_from_pubkey`, `identity.verify`.
- Produces (все — см. `assets/interfaces.md` §3–§3c):
  - `Transaction` с НОВЫМИ полями В КОНЦЕ датакласса (после `data`):
    `nonce: int = 0`, `pubkey: bytes = b""`, `signature: bytes = b""`.
    Порядок полей датакласса НЕ равен порядку байтов: `serialize()` пишет `nonce`
    после `gas` (см. §3 `interfaces.md`), а поля датакласса дописываются в конец,
    чтобы не сломать существующие позиционные вызовы `Transaction(sender, receiver,
    amount, info, kind, gas, data)`.
    `unsigned_serialize()`, `serialize()`, `signed(wallet)`, `verify()`.
  - `Block(..., miner: bytes = b"\x00" * 20)`.
  - `chain.SCHEMA = 2`, `chain.BLOCK_REWARD = 50`, `chain.GENESIS_TIMESTAMP`,
    `chain.GENESIS_HASH`, `chain.MAX_TX_SIZE`, `chain.MAX_BLOCK_SIZE`,
    `chain.IncompatibleChain`.
  - `chain.on_sync_request(from_height, max_blocks) -> list[dict]`;
  - `chain.sync_info() -> {"height": int, "tip": bytes, "genesis": bytes}`;
  - `chain.balance_key(addr)`, `chain.balance_of(addr)`, `chain.next_nonce(addr)`.
  - `db.get_schema()`, `db.set_schema(v)`, `db.read_nonce(addr) -> int`,
    `db.write_nonce(addr, v)`.

- [ ] **Step 1: Написать тесты**

`test_chain_signatures.py`:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import os, tempfile, unittest
os.environ["DOCHACOIN_DB_PATH"] = tempfile.mkdtemp(prefix="dochacoin-sig-")

import chain, db, identity


def wallet():
    return identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))


class TestSignedTransaction(unittest.TestCase):
    def test_signed_roundtrip(self):
        w = wallet()
        tx = chain.Transaction(w.address, b"\x02" * 20, 7, pubkey=w.public_key)
        tx2 = chain.Transaction.deserialize(tx.signed(w).serialize())
        self.assertTrue(tx2.verify())
        self.assertEqual(tx2.amount, 7)

    def test_unsigned_rejected(self):
        w = wallet()
        tx = chain.Transaction(w.address, b"\x02" * 20, 7, pubkey=w.public_key)
        with self.assertRaises(ValueError):
            chain.Transaction.deserialize(tx.serialize())

    def test_wrong_address_rejected(self):
        w, other = wallet(), wallet()
        tx = chain.Transaction(other.address, b"\x02" * 20, 7, pubkey=w.public_key)
        self.assertFalse(chain.Transaction.deserialize(tx.signed(w).serialize()).verify())

    def test_tampered_amount_rejected(self):
        w = wallet()
        raw = bytearray(chain.Transaction(w.address, b"\x02" * 20, 7,
                                          pubkey=w.public_key).signed(w).serialize())
        raw[60] ^= 0xFF  # inside amount
        self.assertFalse(chain.Transaction.deserialize(bytes(raw)).verify())

    def test_tampered_nonce_rejected(self):
        w = wallet()
        raw = bytearray(chain.Transaction(w.address, b"\x02" * 20, 7, nonce=5,
                                          pubkey=w.public_key).signed(w).serialize())
        raw[81] ^= 0xFF  # inside nonce
        self.assertFalse(chain.Transaction.deserialize(bytes(raw)).verify())

    def test_mempool_rejects_unsigned(self):
        chain.mempool.clear()
        db.close(); db.DB_PATH = tempfile.mkdtemp()
        self.assertFalse(chain.add_transaction(
            chain.Transaction(b"\x01" * 20, b"\x02" * 20, 5)))
        self.assertEqual(chain.mempool, [])


class TestGenesis(unittest.TestCase):
    def setUp(self):
        db.close(); db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-genesis-")
        chain.blockchain.clear(); chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_genesis_is_deterministic(self):
        first = chain.create_genesis().hash()
        db.close(); db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-genesis2-")
        chain.blockchain.clear()
        second = chain.create_genesis().hash()
        self.assertEqual(first, second)
        self.assertEqual(chain.GENESIS_HASH, first)

    def test_miner_is_credited(self):
        chain.loadblockchain(); chain.create_genesis()
        w = wallet()
        block = chain.mine_once(miner=w.address)
        self.assertEqual(db.readbc(chain.balance_key(w.address)), chain.BLOCK_REWARD)
        self.assertEqual(block.miner, w.address)


class TestBlockValidation(unittest.TestCase):
    def setUp(self):
        db.close(); db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-val-")
        chain.blockchain.clear(); chain.mempool.clear()
        chain.loadblockchain(); chain.create_genesis()
        self.w = wallet()

    def tearDown(self):
        db.close()

    def _block(self, txs, miner=None):
        prev = chain.blockchain[-1]
        b = chain.Block(transactions=txs, previous_hash=prev.hash(),
                        target=chain.compute_target(prev.height + 1, prev),
                        timestamp=prev.timestamp + 1, height=prev.height + 1,
                        miner=(miner or self.w).address)
        chain.mine_block(b)
        return b

    def test_forged_sender_block_rejected(self):
        victim = wallet()
        forged = chain.Transaction(victim.address, b"\x02" * 20, 1,
                                   pubkey=self.w.public_key)
        block = self._block([forged.signed(self.w)])
        self.assertFalse(chain.validate_block(block, chain.blockchain[-1]))

    def test_negative_amount_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, -100,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_oversized_tx_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 0, kind=1,
                               data=b"\x00" * (chain.MAX_TX_SIZE + 1),
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_replayed_tx_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 0,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertTrue(chain.add_block(self._block([tx])))
        self.assertFalse(chain.add_block(self._block([tx])))  # nonce уже израсходован

    def test_insufficient_funds_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 10 ** 6,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))


class TestIncompatibleSchema(unittest.TestCase):
    def setUp(self):
        db.close(); db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-schema-")
        chain.blockchain.clear(); chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_old_db_without_schema_raises(self):
        db.commit_block(0, b"x", b"\x00" * 32)  # old DB: height present, no meta:schema
        with self.assertRaises(chain.IncompatibleChain):
            chain.loadblockchain()

    def test_current_schema_ok(self):
        db.set_schema(chain.SCHEMA)
        chain.loadblockchain()
```

Review Focus #2 (подделка) покрыт `test_forged_sender_block_rejected` и
`test_wrong_address_rejected`; Review Focus #3 — `TestIncompatibleSchema`.

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `python -m unittest test_chain_signatures -v`
Expected: FAIL — `AttributeError: 'Transaction' object has no attribute 'signed'`
(или `nonce`).

- [ ] **Step 3: Реализовать**

`db.py`:
- `get_schema() -> int | None`, `set_schema(v)`;
- `read_nonce(address: bytes) -> int` (`b"nonce:" + address`, absent = 0),
  `write_nonce(address, value)`;
- `commit_block(..., nonces: dict[bytes, int] | None = None)` пишет `nonce:`-ключи
  в тот же `WriteBatch`.

`chain.py`:
- `SCHEMA = 2`, `BLOCK_REWARD = 50`, `GENESIS_TIMESTAMP = 1735689600`,
  `GENESIS_MINER = b"\x00" * 20`, `MAX_TX_SIZE = 128 * 1024`,
  `MAX_BLOCK_SIZE = 4 * 1024 * 1024`.
- `class IncompatibleChain(Exception)`; ленивый `GENESIS_HASH` (вычисляется из
  genesis-блока, кэшируется в модуле).
- `Transaction`: новые поля `nonce`/`pubkey`/`signature` ДОПИСЫВАЮТСЯ В КОНЕЦ
  датакласса (позиционная совместимость), а `serialize()` кладёт `nonce` после
  `gas` по спецификации;
  `unsigned_serialize()` = `sender..data` ровно по §3 `interfaces.md`;
  `serialize()` = `unsigned_serialize() + pubkey + signature`;
  `signed(wallet)` возвращает НОВЫЙ `Transaction` с `pubkey` и подписью над
  `b"dochacoin:tx:v2:" + unsigned_serialize()`.
- `deserialize`: хвост меньше 96 байт → `ValueError("unsigned transaction")`.
- `verify()`: адрес из pubkey == sender; подпись валидна; любые исключения → False.
- `Block`: поле `miner: bytes = GENESIS_MINER`. `header_bytes()` сохраняет текущий
  порядок `previous_hash, merkle_root, timestamp, nonce, target, height` и добавляет
  `miner` в конец (это меняет хеш всех блоков — потому и новая схема).
  `serialize()`/`deserialize()` — по §3a;
  `to_dict`/`from_dict` — `miner` в hex (отсутствует → нули).
- `validate_block(block, prev)`: Merkle, PoW, связь/высота/target (как сейчас), плюс
  `len(block.serialize()) <= MAX_BLOCK_SIZE`, `len(transactions) <= MAX_TXS_PER_BLOCK`,
  и для каждой транзакции — `validate_tx(tx, block)`: `len(tx.serialize()) <=
  MAX_TX_SIZE`, `tx.verify()`, `kind in (0,1,2)`, `gas >= 0`, для `kind == 0` —
  `amount > 0` и `баланс sender >= amount`. Баланс берётся из оверлея предыдущих
  транзакций блока и `db.readbc`.
- `add_block`: сначала `validate_block`; затем `_apply_transactions` в оверлее;
  недостаток средств при переводе или неверный nonce → блок отвергается целиком
  (`return False`), БД не трогается. Nonce отправителя каждой вошедшей транзакции
  инкрементируется; награда `BLOCK_REWARD` начисляется `block.miner`.
  Одним `WriteBatch` (через `commit_block`) пишутся блок, вершина, storage, code
  и `nonces`.
- `add_transaction(tx)`: `tx.verify()`, `kind`/`amount`-правила,
  `tx.nonce == next_nonce(tx.sender)` (то есть ровно следующий по порядку nonce
  с учётом mempool), затем дедуп.
- `create_genesis()`: `Block(miner=GENESIS_MINER, timestamp=GENESIS_TIMESTAMP,
  target=INITIAL_TARGET)` → `mine_block` → `commit_block` → `db.set_schema(SCHEMA)`.
  Genesis пишется напрямую (`commit_block`), а не через `add_block`, поэтому награда
  за блок 0 никому не начисляется.
- `mine_once(miner: bytes = GENESIS_MINER) -> Block | None`: серверная проверка
  `height == prev.height + 1` перед майнингом.
- `balance_key(address: bytes) -> bytes` = `bytes(address).ljust(32, b"\x00")[:32]`;
  `balance_of(address: bytes) -> int` = `db.readbc(balance_key(address))`.
  `_apply_transactions` обязан использовать `balance_key` (сейчас балансы лежат под
  32-байтным ключом, а 20-байтный адрес в `db.readbc` дал бы 0).
- `next_nonce(address) -> int`: `db.read_nonce(address)` плюс число транзакций этого
  отправителя в mempool (уже лежащих), под `_lock`. Нужен, чтобы отправить несколько
  транзакций подряд до майнинга.
- `on_sync_request(from_height, max_blocks)` под `_lock` — срез `blockchain`.
- `sync_info() -> {"height": int, "tip": bytes, "genesis": bytes}` под `_lock`;
  при пустой цепи `height=-1`, `tip` — нули.
- `loadblockchain()`: схема отсутствует и `db.get_height() == -1` → новая БД,
  `set_schema(SCHEMA)`; схема отсутствует, но `get_height() >= 0` → старая БД,
  `IncompatibleChain`; `schema < SCHEMA` → `IncompatibleChain`.

- [ ] **Step 4: Обновить старые тесты**

`test_main.py`: `TestChain` создаёт транзакции без подписи и блоки без `miner`.
Добавить в `setUp` `self.w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))`
и хелпер:

```python
def signed_tx(w, receiver, amount=0, **kw):
    kw.setdefault("nonce", db.read_nonce(w.address))
    return chain.Transaction(w.address, receiver, amount, pubkey=w.public_key, **kw).signed(w)
```

`test_genesis_and_mine`: `signed_tx(self.w, b"\x02" * 20, 5)`; перед переводом
кошелёк должен иметь средства — `chain.mine_once(miner=self.w.address)`, затем
`chain.add_transaction(...)`, затем `chain.mine_once(miner=self.w.address)`.
`test_tx_block_roundtrip` — использовать подписанную транзакцию.
`test_contract_deploy_and_call_in_block`: deploy/call с `kind=1/2`, `nonce` из
`db.read_nonce`, `mine_once(miner=self.w.address)`; вызов контракта требует
блоков с наградой на `self.w` — добавлять их по мере надобности.

- [ ] **Step 5: Прогнать всё**

Run: `python -m unittest test_main test_chain_signatures -v`
Expected: PASS (test_main — 15 тестов, test_chain_signatures — 15).

- [ ] **Step 6: Commit**

```bash
git add chain.py db.py test_main.py test_chain_signatures.py
git commit -m "feat: signed v2 txs with nonce replay protection, block reward and fixed genesis"
```

---

### Task 5: bootstrap.py — bootstrap + rendezvous сервер

**Files:**
- Create: `bootstrap.py`
- Test: `test_p2p_bootstrap.py`

**Interfaces:**
- Produces: `bootstrap.build_host(port, data_dir, enable_mdns) -> IHost`,
  `bootstrap.serve_rendezvous(host) -> RendezvousService`,
  `bootstrap.lan_ip() -> str`, `bootstrap.format_addr(host, port) -> str`,
  `bootstrap.run(port, data_dir, enable_mdns) -> None` (блокирующий, для CLI).
- Consumes: `libp2p.discovery.rendezvous.RendezvousService`.

- [ ] **Step 1: Написать тест**

`test_p2p_bootstrap.py` — юнит-тест на взаимные вызовы без внешней сети:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import tempfile
import unittest

import trio

import bootstrap
from libp2p.discovery.rendezvous import RendezvousService, RendezvousClient
from libp2p.peer.peerinfo import PeerInfo
from multiaddr import Multiaddr


class TestBootstrap(unittest.TestCase):
    def test_lan_ip_is_not_loopback(self):
        ip = bootstrap.lan_ip()
        self.assertFalse(ip.startswith("127."))

    def test_host_gets_stable_addr_format(self):
        async def go():
            host = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            try:
                async with host.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                    addr = bootstrap.format_addr(host, 0)
                    self.assertTrue(addr.startswith("/ip4/"))
                    self.assertIn("/p2p/", addr)
                    self.assertEqual(addr, bootstrap.format_addr(host, 0))
            finally:
                await host.close()
        trio.run(go)

    def test_client_registers_and_discovers(self):
        async def go():
            srv = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            try:
                async with srv.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                    bootstrap.serve_rendezvous(srv)
                    srv_addr = srv.get_addrs()[0]
                    cli = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
                    try:
                        async with cli.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                            await cli.connect(PeerInfo(srv.get_id(), [srv_addr]))
                            rc = RendezvousClient(cli, srv.get_id())
                            await rc.register(bootstrap.NAMESPACE)
                            peers, _ = await rc.discover(bootstrap.NAMESPACE)
                            self.assertEqual([p.peer_id for p in peers], [cli.get_id()])
                            await rc.close()
                    finally:
                        await cli.close()
            finally:
                await srv.close()
        trio.run(go)
```

Второй тест — это и есть Review Focus #4 (сервер без цепи обслуживает свидания).

- [ ] **Step 2: Убедиться, что падает**

Run: `python -m unittest test_p2p_bootstrap -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'bootstrap'`.

- [ ] **Step 3: Реализовать `bootstrap.py`**

`NAMESPACE = "/dochacoin/1"`. `build_host(port, data_dir, enable_mdns)` —
`libp2p.new_host` с `FileSystemKeyStore(os.path.join(data_dir, "p2p"))`,
`identity_name="bootstrap"`, `listen_addrs=[Multiaddr(f"/ip4/0.0.0.0/tcp/{port}")]`,
`enable_mDNS=enable_mdns`.
`serve_rendezvous(host)` — создаёт и возвращает `RendezvousService(host)`.
`lan_ip()` — UDP-сокет до `8.8.8.8:80`; при `OSError` — `socket.gethostbyname(gethostname())`.
`format_addr(host, port)` — первый адрес из `host.get_addrs()`, если он уже есть;
иначе `/ip4/{lan_ip()}/tcp/{port}/p2p/{host.get_id()}`. Функция идемпотентна.
`run(port, data_dir, enable_mdns)` — `trio.run(_serve, ...)`: `async with host.run([...])` →
`serve_rendezvous` → печать `format_addr` → ждать `SIGINT`
(`trio.open_signal_receiver(signal.SIGINT)` — здесь это законно: `bootstrap.py`
крутит `trio.run` в ГЛАВНОМ потоке) → `host.close()`.
CLI: `--port` (4001), `--data-dir` (`.`), `--no-mdns`.
`if __name__ == "__main__":` — разбор аргументов и `run(...)`.

`RendezvousService` ставит свой stream-handler на хост, поэтому на bootstrap-хосте
нельзя занимать протокол `/rendezvous/1.0.0` чем-то другим.

- [ ] **Step 4: Прогнать тест**

Run: `python -m unittest test_p2p_bootstrap -v`
Expected: PASS (3 теста).

- [ ] **Step 5: Ручная проверка CLI (без сети)**

Run: `timeout 5 python bootstrap.py --port 0 --no-mdns; echo "exit=$?"`
Expected: печатает один multiaddr `/ip4/<ip>/tcp/<port>/p2p/<peer>`, работает до
таймаута и получает `SIGINT` (`trio` завершает цикл) — трейсбеков в выводе нет.

- [ ] **Step 6: Commit**

```bash
git add bootstrap.py test_p2p_bootstrap.py
git commit -m "feat: add bootstrap+rendezvous server"
```

---

### Task 6: p2p.py на libp2p

**Files:**
- Rewrite: `p2p.py`
- Delete: `libp2pp2p.py`
- Test: `test_p2p_node.py`

**Interfaces:**
- Produces: ровно поверхность из `assets/interfaces.md` §1 — `start_network`,
  `start_network_thread`, `shutdown`, `broadcast_transaction`, `broadcast_block`,
  `get_peers_list`, `get_status`, `get_sync_state`, константы
  `NS/TOPIC_TX/TOPIC_BLOCK/SYNC_PROTOCOL`; опциональный `sync_info` в конструкторе
  и `start_network*` (см. §1 `interfaces.md`).
- Consumes: `bootstrap.build_host`? Нет — `p2p` строит свой хост (у него другая
  идентичность); использует `bootstrap.lan_ip()` как утилиту адреса.

- [ ] **Step 1: Написать тесты на выделенные чистые функции**

Вынести в `p2p.py` чистые функции и покрыть их без сети:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
import p2p


class TestPureHelpers(unittest.TestCase):
    def test_encode_decode_line(self):
        msg = {"type": "status", "height": 3}
        self.assertEqual(p2p.decode_line(p2p.encode_line(msg)), msg)

    def test_decode_line_rejects_garbage(self):
        self.assertIsNone(p2p.decode_line(b"not json"))
        self.assertIsNone(p2p.decode_line(b'"a string"'))

    def test_validator_rejects_non_object(self):
        self.assertFalse(p2p.structural_validator(b"[]"))
        self.assertFalse(p2p.structural_validator(b'"text"'))
        self.assertFalse(p2p.structural_validator(b""))
        self.assertTrue(p2p.structural_validator(b'{"transactions": []}'))
        self.assertTrue(p2p.structural_validator(b'{"sender": "00"}'))

    def test_clamp_blocks(self):
        self.assertEqual(p2p.clamp_blocks(1000), 128)
        self.assertEqual(p2p.clamp_blocks(-5), 0)
        self.assertEqual(p2p.clamp_blocks(10), 10)

    def test_sync_plan(self):
        # local=5, remote=9 -> blocks 5..8 requested in one batch
        self.assertEqual(p2p.sync_plan(5, 9, 64), (6, 4))  # next block after tip 5
        self.assertEqual(p2p.sync_plan(9, 9, 64), None)
```

- [ ] **Step 2: Убедиться, что падает**

Run: `python -m unittest test_p2p_node -v`
Expected: FAIL — `ModuleNotFoundError`/`AttributeError`.

- [ ] **Step 3: Реализовать `p2p.py`**

Структура (детали — §5.2 спеки):
- Чистые: `encode_line(dict) -> bytes`, `decode_line(bytes) -> dict | None`,
  `structural_validator(raw: bytes) -> bool`, `clamp_blocks(n) -> int`,
  `sync_plan(local_height, remote_height, batch) -> tuple[int, int] | None`
  (возвращает `(start, count)` блоков для запроса; `None`, если догонять нечего),
  `sync_plan_for_peer(remote_status, local_status)` — `None` при другом `genesis`,
  иначе `sync_plan(...)` по высотам с `batch=64`.
- `P2PNode` — dataclass/класс с `_thread`, `_loop_ready: threading.Event`,
  `_outbound: queue.Queue`, `_peers: set[str]`, `_peer_id: str`, `_addrs: list[str]`,
  `_lock: threading.Lock`, `_stop: threading.Event`, `on_sync_request` (опционален,
  по умолчанию отвечает только `done`).
- `_main()` (trio): строит хост (`FileSystemKeyStore(data_dir/"p2p")`,
  `identity_name="dochacoin"`, `bootstrap=list(bootstrap_addrs)`,
  `addrs_factory=_announce`) и слушает `0.0.0.0/tcp/port` (`port=0` → порт выдаёт ОС).
  `_announce(addrs)` переписывает `0.0.0.0` в `lan_ip()` — так объявляется реальный
  порт и LAN-адрес, без `announce_addrs` (которому нужен уже известный порт).
  Далее: Pubsub+GossipSub с `max_inbound_rpc_size=16 * 1024 * 1024`, читатели топиков,
  исходящая очередь. `RendezvousClient` — только если bootstrap-адрес содержит `/p2p/`.
- Читатель топика: `json.loads(msg.data)` → колбэк; при `True` — `publish` обратно.
- `p2p` НЕ импортирует `chain` (цикл: `chain` импортирует `p2p` для broadcast).
  Всё состояние сети приходит через `sync_info()` — колбэк, который `node.py`
  подставляет как `chain.sync_info`. Без колбэка `height=-1`, genesis — нули.
- Сверка сети: обработчик `status` отвечает `sync_info()` + `genesis`;
  входящий `sync_from(peer)` спрашивает `status` и при другом `genesis`
  логирует предупреждение и НЕ синхронизируется (Review Focus #6).
- Гейт майнинга: `_synced` (threading.Event) снимается, когда `sync_info()` по
  высоте догнал хотя бы один пир с тем же genesis, либо истекли 30 с без пиров
  (Review Focus #7). Наружу — `get_sync_state() -> {"synced": bool, "height": int}`;
  `node.py` ждёт его перед стартом PoW.
- `structural_validator` подключается к обоим топикам как валидатор: он принимает
  любой JSON-объект (проверка «правильное ли это сообщение» — забота `chain.py`).
  Негативные тесты Review Focus #2 проверяют `chain`, а не validator.
- Синк: `host.set_stream_handler(SYNC_PROTOCOL, handler)`, исходящий `sync_from(peer)`
  реализует `assets/interfaces.md` §2; обработчик отвечает на `status` и `get_blocks`.
  Ошибка/таймаут исходящего синка логируется и не роняет узел (Review Focus #5).
- `broadcast_*` кладут в очередь и сразу возвращаются; если узел не запущен —
  no-op с `debug`-логом (иначе `chain.mine_once` в оффлайне и в тестах падал бы).
  Трио-задача выгребает очередь: `try: item = q.get_nowait() except queue.Empty: await trio.sleep(0.05)`.
  Нельзя звать `trio.to_thread` на `queue.get` без таймаута: поток не остановится при `shutdown()`.
- Остановка: `_stop` — `threading.Event`, а трио-цикл проверяет его
  `while not self._stop.is_set(): await trio.sleep(0.2)`. **Никаких
  `trio.open_signal_receiver` в P2P-потоке** — trio разрешает сигналы только в главном
  потоке; SIGINT ловит `main.py`/`bootstrap.py` в главном потоке и вызывает `shutdown()`.
- `shutdown()` ставит `_stop`, ждёт завершения потока (timeout 10 с); после выхода из
  `trio.run` хост закрывается в `finally`.

- [ ] **Step 4: Тесты на синк-план (Review Focus #1)**

Добавить в `TestPureHelpers` (файл `test_p2p_node.py`):

```python
    def test_sync_plan_uses_genesis_and_heights(self):
        # тот же genesis, пир выше -> берём блоки 5..8 пачкой
        mine = {"height": 9, "tip": "aa" * 32, "genesis": "00" * 32}
        ours = {"height": 5, "tip": "bb" * 32, "genesis": "00" * 32}
        self.assertEqual(p2p.sync_plan_for_peer(mine, ours), (6, 4))
        # та же высота -> догонять нечего
        self.assertIsNone(p2p.sync_plan_for_peer(ours, ours))
        # чужой genesis -> не синхронизируемся (Review Focus #6)
        alien = {"height": 9, "tip": "aa" * 32, "genesis": "ff" * 32}
        self.assertIsNone(p2p.sync_plan_for_peer(alien, ours))

    def test_sync_stream_answers_done_for_unknown_heights(self):
        # Review Focus #1: пир просит блоки с высоты, которой у нас нет.
        node = p2p.P2PNode(on_sync_request=lambda start, count: [])
        self.assertEqual(node.sync_reply({"type": "get_blocks", "from": 5, "max": 10}),
                         [{"type": "done"}])
        # без on_sync_request ответ тоже валиден, а не исключение
        self.assertEqual(p2p.P2PNode().sync_reply({"type": "status"}),
                         {"type": "status", "height": -1, "tip": "00" * 32,
                          "genesis": "00" * 32})
        # чужой genesis -> синк не начинается (Review Focus #6)
        self.assertIsNone(p2p.sync_plan_for_peer({"height": 9, "genesis": "ff" * 32},
                                                 {"height": 3, "genesis": "00" * 32}))
```

- [ ] **Step 5: Тест интеграции двух узлов (in-process)**

```python
# в test_p2p_node.py, отдельный класс
class TestTwoNodes(unittest.TestCase):
    def test_tx_propagates_between_nodes(self):
        received = []
        a = p2p.start_network_thread(0, lambda tx: True, lambda b: False,
                                     data_dir=tempfile.mkdtemp(), enable_mdns=False)
        a_addr = a.wait_ready(timeout=20)
        b = p2p.start_network_thread(0, lambda tx: received.append(tx) or True,
                                     lambda blk: False,
                                     data_dir=tempfile.mkdtemp(),
                                     bootstrap_addrs=(a_addr,), enable_mdns=False)
        try:
            b.wait_ready(timeout=20)
            deadline = time.time() + 30
            while time.time() < deadline and not received:
                time.sleep(0.5)
            self.assertTrue(received)
        finally:
            p2p.shutdown(); b.stop(); a.stop()
```

`wait_ready` возвращает `status["addrs"][0]` с `/p2p/<id>` — его можно передать в
`bootstrap_addrs` второй ноды (bootstrap-параметр принимает multiaddr хоста, который
не обязан быть rendezvous-сервером: он нужен только для коннекта). `shutdown()`
гасит модульный узел (последний запущенный через `start_network_thread`); `stop()`
на конкретном `P2PNode` идемпотентен, поэтому двойное гашение безопасно.

Из-за `time` в тесте добавить `import time` в шапку файла.

- [ ] **Step 6: Прогнать**

Run: `python -m unittest test_p2p_node -v`
Expected: PASS (7 чистых + 1 интеграционный). Интеграционный до 40 с.

- [ ] **Step 7: Commit**

```bash
git add p2p.py test_p2p_node.py
git rm libp2pp2p.py
git commit -m "feat: replace FastAPI stub with libp2p node (gossip, rendezvous, sync)"
```

---

### Task 7: node.py — NodeController

**Files:**
- Create: `node.py`
- Test: `test_node.py`

**Interfaces:**
- Produces: `NodeController` (см. `assets/interfaces.md` §6).
- Consumes: `chain`, `p2p`, `identity`, `smartcontract`, `db`.

- [ ] **Step 1: Написать тест**

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import os, tempfile, time, unittest
os.environ["DOCHACOIN_DB_PATH"] = tempfile.mkdtemp(prefix="dochacoin-node-")

import chain, db, node


class TestController(unittest.TestCase):
    def setUp(self):
        db.close(); db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-node-")
        chain.blockchain.clear(); chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_wallet_and_stats_shape(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[], enable_mdns=False)
        keys = {"height", "tip", "mempool", "mining", "mining_pending", "peer_id",
                "address", "balance", "peers", "blocks", "mempool_txs"}
        self.assertEqual(set(c.stats()), keys)

    def test_transfer_requires_signature_and_amount(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[], enable_mdns=False)
        with self.assertRaises(ValueError):
            c.submit_transfer("zz", 0)       # bad hex receiver
        with self.assertRaises(ValueError):
            c.submit_transfer("00" * 20, -1) # negative amount
        tx_hash = c.submit_transfer("00" * 20, 5)
        self.assertEqual(len(tx_hash), 32)   # hex hash
        self.assertEqual(c.stats()["mempool"], 1)

    def test_mining_gate_blocks_until_synced(self):
        # Review Focus #7: сеть запущена, но синхронизация не завершена.
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c._synced = False                      # симулируем закрытый гейт
        c.start_mining()
        time.sleep(0.3)
        self.assertFalse(c.stats()["mining"])
        self.assertTrue(c.stats()["mining_pending"])
        c.stop_mining()
        self.assertFalse(c.stats()["mining_pending"])

    def test_mining_produces_blocks(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[], enable_mdns=False)
        c.start(offline=True)                 # load chain, create genesis, no network
        c.mine_now()                          # synchronous single block for tests
        self.assertEqual(c.stats()["height"], 1)
        self.assertIsNone(c.chain_error)      # exposed attribute

    def test_deploy_and_call(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[], enable_mdns=False)
        addr = c.deploy("00" * 4)             # trivial bytecode
        self.assertEqual(len(addr), 40)       # 20-byte hex
        self.assertEqual(len(c.stats()["mempool_txs"]), 1)
        c.call(addr, [1, 2], gas=50_000)
        self.assertEqual(len(c.stats()["mempool_txs"]), 2)
```

`NodeController.__init__` грузит кошелёк, но НЕ создаёт genesis и не поднимает сеть —
это делает `start(offline=False)`. `offline=True` грузит цепь и создаёт genesis, но
сеть не стартует (нужно тестам и кнопке «только цепь»).

- [ ] **Step 2: Убедиться, что падает**

Run: `python -m unittest test_node -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'node'`.

- [ ] **Step 3: Реализовать**

`NodeController.__init__` сохраняет параметры, инициализирует
`self.chain_error = None`, `self._peer_id = ""`, `self._peer_addrs = []`,
`self._synced = True` (гейт открыт, пока сеть не запущена — оффлайн-режим и тесты),
грузит кошелёк
(`identity.Wallet.load(os.path.join(data_dir, "wallet.pem"))`), но НЕ запускает сеть
(сеть запускает `start()`). `start(offline=False)`: `chain.loadblockchain()` →
`chain.create_genesis()` при пустой цепи → если не `offline`, то
`p2p.start_network_thread(self.port, chain.on_tx_received, chain.on_block_received,
data_dir=self.data_dir, bootstrap_addrs=tuple(self.bootstrap_addrs),
enable_mdns=self.enable_mdns, on_sync_request=chain.on_sync_request,
sync_info=chain.sync_info)`.
Оба колбэка — из `chain.py` (добавляются в Task 4 рядом с `on_tx_received`):
`chain.on_sync_request(from_height, max_blocks)` → `[b.to_dict() for b in
blockchain[from_height:from_height+max_blocks]]` под `_lock`, и
`chain.sync_info()` → `{"height": H, "tip": bytes, "genesis": GENESIS_HASH}`.
`submit_transfer` валидирует hex и `amount > 0`,
строит `chain.Transaction(wallet.address, receiver, amount,
nonce=chain.next_nonce(wallet.address), pubkey=wallet.public_key).signed(wallet)`,
вызывает `chain.add_transaction`, при `False` — `ValueError("rejected")`, возвращает
`tx.hash().hex()`. `deploy`/`call` — `kind=1`/`kind=2`, `nonce` тот же, что у перевода. `mine_now()` — синхронный
`chain.mine_once(miner=self.wallet.address)` (для тестов и кнопки «блок сейчас»). `start_mining()` — поток
с `threading.Event`, интервал `chain.BLOCK_INTERVAL`; перед первым PoW поток ждёт
`p2p.get_sync_state()["synced"]` (или `SYNC_GATE_TIMEOUT = 30` c без пиров);
пока ждёт, `mining` остаётся `False`, а `stats()["mining"]` — `False`, но
`stats()["mining_pending"] = True` (TUI пишет «ожидание синхронизации»).
`start_mining` при `offline=True` (тест/без сети) гейт не применяет.
`stats()` читает под `chain._lock`
только высоту/вершину/mempool и делает снимки `blocks[-10:]`, `mempool_txs[-20:]`.
Он должен работать и ДО `start()`: `height` = `chain.blockchain[-1].height` или `-1`
на пустой цепи, `tip` = hex-хеш вершины или `"00" * 32`; если сеть не запущена,
`peers=[]`, `peer_id=""`; `balance` — `db.readbc(wallet.address)`. `chain_error` — последнее
исключение майнера или `None`.

- [ ] **Step 4: Прогнать**

Run: `python -m unittest test_node -v`
Expected: PASS (5 тестов).

- [ ] **Step 5: Commit**

```bash
git add node.py test_node.py
git commit -m "feat: add NodeController facade for headless and TUI"
```

---

### Task 8: tui.py — экраны Textual

**Files:**
- Create: `tui.py`
- Test: `test_tui.py`

**Interfaces:**
- Produces: `tui.DochacoinApp(controller)`, `tui.HeaderBar`, `tui.OverviewTab`,
  `tui.WalletTab`, `tui.ContractsTab`, `tui.format_stats(stats: dict) -> dict[str, str]`.
- Consumes: `node.NodeController`.

- [ ] **Step 1: Написать тест (Textual test harness)**

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio, tempfile, unittest

import tui
from textual.widgets import Static


class FakeController:
    def __init__(self):
        self.mining = False
        self.calls = []
    def stats(self):
        return {"height": 3, "tip": "ab" * 32, "mempool": 1, "mining": self.mining,
                "mining_pending": False,
                "peer_id": "12D3Koo", "address": "cd" * 20, "balance": 100,
                "peers": ["/ip4/10.0.0.2/tcp/4001"],
                "blocks": [{"height": 3, "hash": "ef" * 32, "txs": 2}],
                "mempool_txs": [{"hash": "aa" * 32}]}
    def start_mining(self): self.mining = True; self.calls.append("start")
    def stop_mining(self): self.mining = False; self.calls.append("stop")
    def submit_transfer(self, receiver, amount): self.calls.append(("tx", receiver, amount)); return "bb"*32
    def deploy(self, code): self.calls.append(("deploy", code)); return "cc"*20
    def call(self, addr, args, gas=100_000): self.calls.append(("call", addr, tuple(args))); return "dd"*32


class TestTui(unittest.TestCase):
    def run_app(self, app):
        async def go():
            async with app.run_test() as pilot:
                await pilot.pause()
                return app
        return asyncio.run(go())

    def test_header_shows_height(self):
        app = self.run_app(tui.DochacoinApp(FakeController()))
        text = str(app.query_one("#status-line", Static).render())
        self.assertIn("3", text)

    def test_m_key_toggles_mining(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.press("m")
                await pilot.pause()
            return app
        app = asyncio.run(go())
        self.assertEqual(app.controller.calls, ["start"])

    def test_format_stats(self):
        out = tui.format_stats(FakeController().stats())
        self.assertEqual(out["height"], "3")
        self.assertIn("вкл", out["mining"])
        self.assertEqual(out["mempool"], "1")


class TestBadPeerDoesNotBreakUi(unittest.TestCase):
    """Review Focus #5: живой узел, но stats() падает (битый синк-пир)."""

    def test_bad_stats_does_not_crash(self):
        class Broken:
            def stats(self):
                raise RuntimeError("sync stream broken")
            def stop_mining(self): pass

        async def go():
            app = tui.DochacoinApp(Broken())
            async with app.run_test() as pilot:
                await pilot.pause()
                await app.refresh_stats()
            return app

        app = asyncio.run(go())  # не должно бросить исключение
        self.assertTrue(any("sync stream broken" in line for line in app.log_lines))
```

- [ ] **Step 2: Убедиться, что падает**

Run: `python -m unittest test_tui -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'tui'`.

- [ ] **Step 3: Реализовать `tui.py`**

`DochacoinApp(App)` с `CSS` (тёмная тема, `HeaderBar` сверху — `Static(id="status-line")`),
`TabbedContent` из трёх `TabPane`: «Обзор» (`DataTable` пиров, `DataTable` блоков,
`RichLog`), «Кошелёк» (адрес, баланс, `Input` получателя, `Input` суммы, `Button`),
«Контракты» (`TextArea` байткода, `Button` деплоя, `Input` адреса/аргументов/газа,
`Button` вызова). Клавиши через `BINDINGS`: `m` — майнинг, `t` — вкладка «Кошелёк»,
`d` — вкладка «Контракты», `q` — выход.
`set_interval(0.5, self.refresh_stats)` обновляет `status-line` и таблицы из
`controller.stats()`. `refresh_stats` целиком обёрнут в `try/except Exception:
self.log_error(e)`; `log_error` пишет в `RichLog` и в `self.log_lines`. Все
обработчики кнопок делают то же — UI не падает.

`format_stats` — чистая функция: `{"height": str(...), "tip": tip[:16] + "…",
"mining": "вкл"/"выкл", "mempool": str(...)}`.

- [ ] **Step 4: Прогнать**

Run: `python -m unittest test_tui -v`
Expected: PASS (4 теста: header, клавиша `m`, `format_stats`, падающий контроллер).

- [ ] **Step 5: Commit**

```bash
git add tui.py test_tui.py
git commit -m "feat: add Textual dashboard with wallet and contracts tabs"
```

---

### Task 9: main.py — CLI, headless, запуск TUI

**Files:**
- Rewrite: `main.py`
- Modify: `requirements.txt` (убрать fastapi/uvicorn/httpx, добавить libp2p/textual/cryptography)
- Test: `test_cli.py`

**Interfaces:**
- Produces: `main.parse_args(argv) -> argparse.Namespace`, `main.main(argv) -> int`,
  `main.run_headless(controller, mine: bool) -> None`.
- Consumes: `node.NodeController`, `tui.DochacoinApp`, `chain`, `db`, `p2p`.

- [ ] **Step 1: Написать тест**

```python
# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
import main


class TestCli(unittest.TestCase):
    def test_defaults(self):
        a = main.parse_args([])
        self.assertEqual(a.port, 8080)
        self.assertFalse(a.headless)
        self.assertFalse(a.mine)
        self.assertIsNone(a.data_dir)
        self.assertEqual(a.bootstrap, [])

    def test_flags(self):
        a = main.parse_args(["--headless", "--mine", "--port", "9000",
                             "--data-dir", "x", "--bootstrap", "/ip4/1.2.3.4/tcp/1/p2p/X"])
        self.assertTrue(a.headless and a.mine)
        self.assertEqual(a.port, 9000)
        self.assertEqual(a.bootstrap, ["/ip4/1.2.3.4/tcp/1/p2p/X"])
```

- [ ] **Step 2: Убедиться, что падает**

Run: `python -m unittest test_cli -v`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'parse_args'`
(старый `main.py` парсит аргументы внутри `main()`).

- [ ] **Step 3: Реализовать**

`main.py` (≈40 строк): `parse_args` с флагами `--port` (8080), `--mine`, `--headless`,
`--data-dir`, `--bootstrap` (action="append", default=[]), `--no-mdns`.
`main()`: выставляет `DOCHACOIN_DB_PATH`, создаёт `NodeController`, `controller.start()`
(цепь загружается, genesis при пустой БД, сеть стартует в фоновом потоке), при
`--headless` — `run_headless`, иначе `tui.DochacoinApp(controller).run()`.
В `finally` — `controller.stop()`, `db.close()`.
`run_headless(controller, mine: bool)`: если `mine` — `controller.start_mining()`,
затем `signal.signal(signal.SIGINT, lambda *_: controller.stop())` и
`threading.Event().wait()`; никакого `asyncio`/`trio` в главном потоке.

`git mv test_main.py test_chain_core.py` — старое имя теста расходится с новым
смыслом `main.py` (см. заметку в конце `assets/agents-md-content.md`).

- [ ] **Step 4: Прогнать весь набор**

Run: `python -m unittest discover -s . -p "test_*.py" -v`
Expected: PASS — все тесты (test_chain_core, test_agents_md, test_identity, test_chain_signatures,
test_p2p_bootstrap, test_p2p_node, test_node, test_tui, test_cli).

- [ ] **Step 5: Проверить, что headless-нода стартует и останавливается**

Run: `timeout 8 python main.py --headless --port 0 --data-dir "$CLAUDE_JOB_DIR/tmp/n1" --no-mdns; echo "exit=$?"`
Expected: стартует без исключений, по таймауту выходит non-zero только из-за `timeout` —
в логе нет трейсбеков, кроме `KeyboardInterrupt`/`CancelledError`.

- [ ] **Step 6: Commit**

```bash
git add main.py requirements.txt test_cli.py
git commit -m "feat: Textual entry point with headless mode and CLI flags"
```

---

### Task 10: readme.md, чистка и финальная проверка

**Files:**
- Modify: `readme.md` (разделы «Установка и запуск», «P2P», «TUI»)
- Modify: `requirements.txt` (подтвердить финальные версии)
- Delete: `p2p.py`-остатки FastAPI, если остались (grep `fastapi|uvicorn|httpx`)

**Interfaces:**
- Produces: согласованная документация; `grep` без совпадений.

- [ ] **Step 1: Обновить readme**

Переписать блок «Установка и запуск ноды»: шесть команд из `AGENTS.md`, объяснение
`bootstrap.py` и флага `--bootstrap`, три режима TUI (`m`, `t`, `d`), `--headless`,
и предупреждение «смена формата транзакций = новая schema, старый data-dir удалить».

- [ ] **Step 2: Проверить, что HTTP-заглушки не осталось**

Run: `grep -rn "fastapi\|uvicorn\|httpx\|zeroconf" --include="*.py" --include="*.txt" .`
Expected: ни одного совпадения в `requirements.txt` и коде; `zeroconf` может встречаться
только как транзитивная зависимость (не импортируется напрямую) — импортов `zeroconf`
в проекте быть не должно.

- [ ] **Step 3: Прогнать полный набор тестов**

Run: `python -m unittest discover -s . -p "test_*.py" -v`
Expected: PASS, без пропусков и ошибок.

- [ ] **Step 4: Commit**

```bash
git add readme.md requirements.txt
git commit -m "docs: document libp2p P2P, bootstrap and TUI"
```
