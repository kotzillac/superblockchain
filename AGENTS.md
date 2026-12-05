# AGENTS.md — карта проекта

Dochacoin (Superblockchain) — блокчейн с PoW на кастомном хеше `dHeavyHash`, регистрово-стековой VM на базе RV32I (`dvm`), хранилищем RocksDB и P2P на libp2p. **Прочитай этот файл перед тем, как трогать код.**

## Что это

- Блокчейн с PoW на кастомном `dHeavyHash` (`dHeavyHash.py`).
- Регистрово-стековая VM `dvm` (RV32I + ECALL-сисколлы, `dvm.pyx`, `smartcontract.py`).
- Хранилище — RocksDB через `rocksdict` (`db.py`).
- P2P — libp2p: GossipSub + rendezvous + синхронизация блоков (`p2p.py`).
- Интерфейс — Textual TUI в `main.py` + `tui.py`; `--headless` для серверов.

## Карта файлов

| Файл | Ответственность |
|---|---|
| `main.py` | CLI и точка входа: запускает TUI или `--headless` |
| `tui.py` | Экраны и виджеты Textual |
| `logs.py` | Настройка logging: консоль для `--headless`, `LogStore` для TUI |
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
| `requirements-dev.txt` | Ruff и mypy (для CI и локальных проверок) |
| `pyproject.toml` | Конфигурация Ruff и mypy |
| `.github/workflows/ci.yml` | CI: тесты, линтер, тайпчекер на каждый PR |
| `docs/superpowers/` | Спеки и планы |

## Команды

```bash
pip install -r requirements.txt          # зависимости
pip install -r requirements-dev.txt      # ruff + mypy
python setup.py build_ext --inplace      # собрать dvm.*.pyd
python -m unittest discover -s . -p "test_*.py" -v   # тесты
ruff check .                             # линтер
mypy                                     # тайпчекер
python main.py                           # TUI
python main.py --headless --port 8080    # нода без TUI
python bootstrap.py --port 4001          # bootstrap + rendezvous
```

## Поток данных

1. `NodeController.submit_transfer` подписывает транзакцию ключом кошелька.
2. `chain.add_transaction` проверяет подпись и кладёт в mempool.
3. `chain.mine_once` собирает блок, считает Merkle-корень и ищет nonce `dHeavyHash`.
4. `db.commit_block` атомарно пишет блок, вершину и записи хранилища.
5. `p2p.broadcast_block` рассылает блок в GossipSub; отставшие узлы догоняют через `/dochacoin/sync/1.0.0`.

## Правила

- Все файлы начинаются со строки `# SPDX-License-Identifier: GPL-3.0-or-later`.
- Транзакция без валидной ed25519-подписи не попадает ни в mempool, ни в блок.
- `nonce` транзакции равен `chain.next_nonce(sender)`; повторное использование nonce отклоняется.
- Блок валидируется целиком: подпись, лимиты размера, баланс, nonce. Невалидный блок не применяется частично.
- Формат транзакции и блока зафиксирован версией схемы (`meta:schema = 3`); менять формат — значит поднимать версию.
- Дедупликацию делает `chain.add_transaction`, а не validator libp2p: validator, вернувший `False`, останавливает пересылку сообщения.
- Майнинг и любые блокирующие вызовы — только вне event loop (поток `trio` для P2P, поток майнера для PoW); PoW не стартует до синхронизации с сетью.
- Тест на каждое изменение поведения; тесты запускаются `python -m unittest`.
- Merge в `main` только зелёным CI: тесты, `ruff check` и `mypy` обязаны пройти (`.github/workflows/ci.yml`).

## Формат данных

- Транзакция v3: `sender(20) receiver(20) amount(32) kind(1) gas(8) nonce(8) info_len(4) info data_len(4) data pubkey(32) signature(64) status(1) gas_left(8) ret_len(4) return_data`.
- Поля `status(1) gas_left(8) return_data` — результат исполнения вызова: их пишет майнер после прогонки контракта, подпись их не покрывает, каждый узел переисполняет и сверяет. `status`: 0 — успех, 1 — revert/out-of-gas.
- Блок: `previous_hash(32) merkle_root(32) timestamp(8) nonce(8) target(32) height(8) miner(20) tx_count(4) txs`.
- Ключи RocksDB: `storage:<20><32>` (слот контракта: адрес + ключ), `balance:<20>` (баланс любого адреса), `block:<8>`, `code:<20>`, `nonce:<20>`, `meta:height`, `meta:hash`, `meta:schema`.

## Где смотреть дальше

- `readme.md` — обзор проекта и установка.
- `docs/superpowers/specs/` — дизайн-документы.
- `docs/superpowers/plans/` — планы реализации.
