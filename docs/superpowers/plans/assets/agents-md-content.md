# AGENTS.md — its content contract

## Purpose

`AGENTS.md` is the first file an AI agent or new contributor reads. It must answer,
without any other lookup: what this project is, which file does what, which commands
work, how data flows, and which rules govern changes. It is a project map, not a
tutorial — no essays, no duplicated code.

**Path:** `docs/superpowers/plans/assets/agents-md-content.md` (this file).
**Delivered to:** repo root as `AGENTS.md`.

## Required outline (headings exact, in this order)

1. `# AGENTS.md — карта проекта`
2. `## Что это`
3. `## Карта файлов`
4. `## Команды`
5. `## Поток данных`
6. `## Правила`
7. `## Формат данных`
8. `## Где смотреть дальше`

## 1. `# AGENTS.md — карта проекта`

One paragraph, 2–3 sentences: Dochacoin (Superblockchain) — блокчейн с PoW на
`dHeavyHash`, регистрово-стековой VM (RV32I, `dvm`), хранилищем RocksDB и P2P на
libp2p. Then the one-line rule, verbatim: **«Прочитай этот файл перед тем, как
трогать код.»**

## 2. `## Что это`

Five bullets, each one line:
- Блокчейн с PoW на кастомном `dHeavyHash` (`dHeavyHash.py`).
- Регистрово-стековая VM `dvm` (RV32I + ECALL-сисколлы, `dvm.pyx`, `smartcontract.py`).
- Хранилище — RocksDB через `rocksdict` (`db.py`).
- P2P — libp2p: GossipSub + rendezvous + синхронизация блоков (`p2p.py`).
- Интерфейс — Textual TUI в `main.py` + `tui.py`; `--headless` для серверов.

## 3. `## Карта файлов`

Markdown table, header `| Файл | Ответственность |`. Rows exactly for:

| Файл | Ответственность |
|---|---|
| `main.py` | CLI и точка входа: запускает TUI или `--headless` |
| `tui.py` | Экраны и виджеты Textual |
| `node.py` | `NodeController`: старт/стоп узла, майнинг, кошелёк, контракты |
| `chain.py` | Транзакции, блоки, Merkle, PoW, состояние цепи |
| `p2p.py` | libp2p-узел: GossipSub, discovery, синхронизация, синхронный API |
| `bootstrap.py` | Bootstrap-узел + rendezvous-сервер |
| `identity.py` | ed25519-ключи, адреса, подписи транзакций |
| `db.py` | RocksDB: слоты, блоки, код контрактов, метаданные |
| `smartcontract.py` | Хост-часть DVM, сисколлы, ассемблер |
| `dvm.pyx` | Интерпретатор RV32I (Cython) |
| `dHeavyHash.py` | PoW-хеш на numpy |
| `test_*.py` | Модульные тесты (`python -m unittest`) |
| `requirements.txt` | Python-зависимости |
| `docs/superpowers/` | Спеки и планы |

## 4. `## Команды`

One fenced `bash` block:

```bash
pip install -r requirements.txt          # зависимости
python setup.py build_ext --inplace      # собрать dvm.*.pyd
python -m unittest discover -s . -p "test_*.py" -v   # тесты
python main.py                           # TUI
python main.py --headless --port 8080    # нода без TUI
python bootstrap.py --port 4001          # bootstrap + rendezvous
```

## 5. `## Поток данных`

Numbered list, five items:
1. `NodeController.submit_transfer` подписывает транзакцию ключом кошелька.
2. `chain.add_transaction` проверяет подпись и кладёт в mempool.
3. `chain.mine_once` собирает блок, считает Merkle-корень и ищет nonce `dHeavyHash`.
4. `db.commit_block` атомарно пишет блок, вершину и записи хранилища.
5. `p2p.broadcast_block` рассылает блок в GossipSub; отставшие узлы догоняют через `/dochacoin/sync/1.0.0`.

## 6. `## Правила`

Eight bullets, verbatim:
- Все файлы начинаются со строки `# SPDX-License-Identifier: GPL-3.0-or-later`.
- Транзакция без валидной ed25519-подписи не попадает ни в mempool, ни в блок.
- `nonce` транзакции равен `chain.next_nonce(sender)`; повторное использование nonce отклоняется.
- Блок валидируется целиком: подпись, лимиты размера, баланс, nonce. Невалидный блок не применяется частично.
- Формат транзакции и блока зафиксирован версией схемы (`meta:schema = 2`); менять формат — значит поднимать версию.
- Дедупликацию делает `chain.add_transaction`, а не validator libp2p: validator, вернувший `False`, останавливает пересылку сообщения.
- Майнинг и любые блокирующие вызовы — только вне event loop (поток `trio` для P2P, поток майнера для PoW); PoW не стартует до синхронизации с сетью.
- Тест на каждое изменение поведения; тесты запускаются `python -m unittest`.

## 7. `## Формат данных`

Three bullets, exact byte layouts:
- Транзакция v2: `sender(20) receiver(20) amount(32) kind(1) gas(8) nonce(8) info_len(4) info data_len(4) data pubkey(32) signature(64)`.
- Блок: `previous_hash(32) merkle_root(32) timestamp(8) nonce(8) target(32) height(8) miner(20) tx_count(4) txs`.
- Ключи RocksDB: `storage:<32>`, `block:<8>`, `code:<20>`, `meta:height`, `meta:hash`, `meta:schema`.

## 8. `## Где смотреть дальше`

Three bullets: `readme.md` (обзор и установка), `docs/superpowers/specs/`
(дизайн-документы), `docs/superpowers/plans/` (планы реализации).

---

## Renaming note (applies to Task 3 and Task 9)

While `main.py` is still the chain core, tests import `chain` and the file keeps its
name. In Task 9 — once `main.py` becomes the CLI — `git mv test_main.py test_chain_core.py`
so the test file name no longer clashes with the new entry point. `unittest discover`
picks it up automatically.
