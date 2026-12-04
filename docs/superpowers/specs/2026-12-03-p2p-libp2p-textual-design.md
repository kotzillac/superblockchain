# Дизайн: P2P на libp2p, bootstrap+rendezvous, Textual-интерфейс

Дата: 2026-12-03
Статус: на ревью у человека

## 1. Зачем

Сейчас сеть Dochacoin — это HTTP-заглушка: `p2p.py` поднимает FastAPI на порту,
ищет соседей через mDNS и шлёт им POST `/tx` и `/block`. Проблемы:

- нет идентичности узла: любой может сказать «я — этот адрес», транзакции не подписаны;
- нет обнаружения за пределами локальной сети (mDNS видит только LAN);
- узел, пропустивший блоки, не может догнать цепь — истории нет ни у кого, кроме него самого;
- нет интерфейса: чтобы отправить транзакцию, надо руками писать клиент к HTTP.

Нужно: настоящий P2P-слой на libp2p, отдельный сервер bootstrap+свиданий,
подписи транзакций ed25519 и красивый TUI на Textual, через который видно
сеть и можно пользоваться кошельком и контрактами.

## 2. Ограничения (проверено на машине)

- `libp2p 0.8.1` работает только под **trio**; `textual 8.2.8` — только под **asyncio**.
  Оба в одном потоке жить не могут → P2P крутится в отдельном потоке через `trio.run`.
- `RendezvousService` / `RendezvousClient` (namespace, TTL 7200) работают;
  `new_host(bootstrap=[...])` сам коннектится к серверу.
- Topic-validator, вернувший `False`, **останавливает и пересылку** сообщения соседям.
  Значит, дедупликацию на validator вешать нельзя; дедуп — в `chain.add_transaction`.
- `max_inbound_rpc_size` по умолчанию 1 МиБ; блок на 1000 транзакций в него не влезет,
  лимит поднимаем явно.
- `FileSystemKeyStore(dir)` + `identity_name` дают стабильный peer-id между запусками.
- `dHeavyHash` ≈ 3.5 мс/хеш → майнинг обязан идти в рабочем потоке, иначе TUI замрёт.
- `cryptography 50` доступна для ed25519 (import из libp2p тянет её транзитивно).
- Текущий `main.py` — и ядро цепи, и точка входа; тесты импортируют `main`.
  Ядро переезжает в `chain.py`, `main.py` становится тонким TUI-входом.

## 3. Цели и не-цели

**Цели**
1. `AGENTS.md` в корне — карта проекта для агентов и новых людей.
2. P2P на libp2p: обнаружение (bootstrap/rendezvous + mDNS), GossipSub для tx/блоков,
   stream-протокол догона цепи.
3. `bootstrap.py` — один процесс: bootstrap-узел + rendezvous-сервер.
4. Транзакции с подписью ed25519; адрес выводится из ключа; неподписанная
   транзакция не попадает ни в mempool, ни в блок.
5. `main.py` на Textual: статус узла, пиры, блоки, mempool, лог, кошелёк,
   отправка перевода, деплой и вызов контрактов, старт/стоп майнинга.
6. `--headless` сохраняет прежнее поведение (сервер/CI, без TUI).

**Не-цели**
- Консенсус, форки и реорганизации: по-прежнему «первый принятый блок выигрывает»,
  без откатов. Чтобы это не ломало сеть по умолчанию, PoW не стартует до
  первичной синхронизации (см. 5.5).
- Шифрование ключей кошелька паролем, аппаратные кошельки.
- Транспорты QUIC/WebRTC, NAT traversal сверх того, что даёт libp2p из коробки.
- Публичный дефолтный bootstrap-адрес: адрес задаётся флагом.

**Анти-цели** (считаем провалом, даже если «работает»)
- TUI, который замирает на время майнинга или синхронизации.
- Приём в цепь транзакции с поддельным `sender`.
- Сеть, где поздний узел навсегда отстаёт от остальных.

## 4. Рассмотренные подходы к синхронизации

**A. Rendezvous + GossipSub + stream-протокол догона — выбран.**
Свидания дают адреса пиров, GossipSub разносит новые tx/блоки, а
`/dochacoin/sync/1.0.0` (NDJSON поверх стрима) отдаёт блоки, начиная с нужной высоты.
Покрывает и «живую» сеть, и догон после офлайна. Цена — один небольшой протокол.

**B. Только GossipSub.** На порядок проще, но узел, стартовавший после genesis,
истории не получит никогда. Для блокчейна неприемлемо.

**C. KadDHT + bitswap.** Канонично для libp2p, но требует ключей «высота → блок»,
шардирования значений и аккуратной валидации. Для pre-testnet — избыточная сложность.

## 5. Решение

### 5.1 Идентичность и подписи (`identity.py`)

- `Wallet`: ed25519-ключ (`cryptography`), `public_key: bytes` (32),
  `address: bytes` = `BLAKE3(b"dochacoin:address:" + pubkey)[:20]`.
- `sign_message(data)`, `verify_message(pubkey, data, sig)`; `save(path)` / `load(path)` —
  ключ в PEM (`PKCS8`, без пароля), файл `0o600`; путь по умолчанию
  `<data-dir>/wallet.pem`.
- `Transaction` получает поля `nonce: int`, `pubkey: bytes` и `signature: bytes`.
  Подписываемое сообщение — `b"dochacoin:tx:v2:" + unsigned_serialize()`.
- Формат v2: `sender(20) receiver(20) amount(32) kind(1) gas(8) nonce(8) info_len(4)
  info data_len(4) data pubkey(32) signature(64)`.
  `deserialize` требует ровно v2; v1-транзакции дают `ValueError("unsigned transaction")`.
- `verify_tx(tx) -> bool`: `address(pubkey) == tx.sender` и подпись валидна.
- **Защита от replay:** у каждого адреса хранится счётчик `nonce` (ключ
  `b"nonce:" + address(20)`). Транзакция принимается, только если её `nonce` равен
  текущему счётчику отправителя; при применении счётчик инкрементируется в том же
  `WriteBatch`, что и блок. Повторная транзакция с тем же nonce отвергается.
- Схема БД получает `meta:schema = 2`. Правило `loadblockchain`:
  - `meta:schema` отсутствует и `meta:height` отсутствует → пустая БД, пишем
    `meta:schema = 2` и создаём genesis;
  - `meta:schema` отсутствует, но `meta:height` есть → БД старого формата:
    `IncompatibleChain` («удалите data-dir и пересоздайте цепь»);
  - `meta:schema < 2` → `IncompatibleChain`;
  - `meta:schema >= 2` → обычная загрузка.

### 5.1a Экономика и genesis

- **Детерминированный genesis:** блок 0 строится из фиксированных значений
  (`timestamp=GENESIS_TIMESTAMP`, `target=INITIAL_TARGET`, `miner=20 нулевых байт`,
  `previous_hash=ZERO_HASH`, без транзакций) и детерминированно майнится. Хеш
  `GENESIS_HASH` вычисляется лениво и кэшируется. Два узла получают один и тот же genesis.
- **Награда за блок:** в заголовок блока добавляется адрес майнера `miner(20)`.
  При применении блока майнеру начисляется `BLOCK_REWARD = 50`. Это единственный
  источник монет; расходы без баланса невозможны.
- **Сверка сети:** ответ `status` синк-протокола несёт `genesis` (hex). Если у пира
  другой genesis, узел не синхронизируется с ним и пишет ошибку в лог.

### 5.1b Правила валидности блока

`validate_block` проверяет: Merkle-корень, PoW ниже target, связь с предыдущим блоком,
высоту и target, `len(serialize()) <= MAX_BLOCK_SIZE` (4 МиБ),
`len(transactions) <= MAX_TXS_PER_BLOCK`, а также каждую транзакцию:
`len(raw) <= MAX_TX_SIZE` (128 КиБ), `verify_tx`, `kind in {0,1,2}`, для `kind=0`
`amount > 0`, `gas >= 0`.

Применение блока атомарно: если у транзакции неверный nonce, недостаточно средств
(для перевода), или она невалидна — блок отвергается ЦЕЛИКОМ. Отказы уровня контракта
(revert, out-of-gas, отсутствие кода) — это нормальный исход исполнения: блок
валиден, записи контракта не применяются.


### 5.2 P2P (`p2p.py`, переписан)

Модуль отдаёт **синхронный, потокобезопасный** API (сохраняем имена, которые уже
зовёт `chain.py`/`main.py`):

```python
start_network(port, on_tx_received, on_block_received, *,
              data_dir=".", bootstrap_addrs=(), enable_mdns=True,
              on_sync_request=None, sync_info=None) -> None   # блокирующий
start_network_thread(...) -> P2PNode                          # не блокирует
shutdown() -> None
broadcast_transaction(tx_dict: dict) -> None   # no-op, если узел не запущен
broadcast_block(block_dict: dict) -> None      # no-op, если узел не запущен
get_peers_list() -> list[str]
get_status() -> dict          # peer_id, addrs, peers
get_sync_state() -> dict      # {"synced": bool, "height": int}
sync_plan_for_peer(remote_status, local_status) -> tuple[int, int] | None
```

`p2p` не импортирует `chain` (цикл). Своё состояние цепи он получает через
`sync_info()` — колбэк, который передаёт `node.py` (`chain.sync_info`).

Внутри — `P2PNode`, который живёт в своём потоке (`trio.run(self._main)`):

1. Хост: `new_host(keystore=FileSystemKeyStore(data_dir/"p2p"), identity_name="dochacoin",
   auto_persist=True, listen_addrs=[/ip4/0.0.0.0/tcp/port],
   addrs_factory=<0.0.0.0 → LAN-IP>, bootstrap=bootstrap_addrs,
   enable_mDNS=enable_mdns)`. `addrs_factory` нужен потому, что `announce_addrs`
   требует уже известный порт, а при `port=0` его назначает ОС.
2. Pubsub: `Pubsub(host, GossipSub(protocols=["/meshsub/1.2.0"], degree=6, ...),
   max_inbound_rpc_size=16 МиБ)`; запуск через `background_trio_service`.
   Топики `dochacoin/tx`, `dochacoin/block`.
3. Валидаторы: только структурные (`json.loads(data)` — объект с нужными ключами).
   Семантическая проверка и дедуп — в колбэках цепи. `False` — только для мусора.
4. Читатель топиков: `async for msg` → `json.loads` → колбэк цепи; если колбэк
   вернул `True` (новое) — переопубликовать.
5. Discovery:
   - если есть `bootstrap_addrs`: `RendezvousClient(host, rendezvous_peer).register(NAMESPACE)`
     и периодический `discover(NAMESPACE)` (раз в 30 с) → `connect` к новым пирам;
   - mDNS (если включён) — как LAN-fallback.
6. На каждый новый коннект — догон: `status` → если у пира выше, тянуть блоки пачками
   по 64 до совпадения, максимум 512 блоков за подключение. Плюс периодический
   обход пиров раз в 60 с.
7. Stream-протокол `/dochacoin/sync/1.0.0`, NDJSON-строки:
   - `{"type":"status"}` → `{"type":"status","height":H,"tip":"<hex>","genesis":"<hex>"}`
   - `{"type":"get_blocks","from":N,"max":M}` → до M строк
     `{"type":"block","height":h,"block":{...}}`, затем `{"type":"done"}`
   Обработчик сервера вызывает `on_sync_request(from_height, max) -> list[dict]`.
   Перед догоном клиент сравнивает `genesis`; при расхождении синк не начинается.
8. Исходящая очередь: `queue.Queue`; trio-задача выгребает и публикует. Поэтому
   `broadcast_*` из UI/цепи никогда не блокируются и не трогают чужой loop.
9. Состояние для UI (`_peers`, `_status`) — под `threading.Lock`, снимки возвращаются копией.

### 5.3 Bootstrap + свидания (`bootstrap.py`)

Отдельный процесс: хост libp2p + `RendezvousService(host)`, namespace
`/dochacoin/1`. Флаги: `--port` (4001), `--data-dir`, `--no-mdns`. Печатает готовый multiaddr `/ip4/<LAN-IP>/tcp/<port>/p2p/<peer-id>`,
который клиенты передают в `--bootstrap`.

### 5.4 Ядро цепи (`chain.py`)

Переезд из `main.py` 1:1: `Transaction`, `Block`, Merkle, `mine_block`,
`validate_block`, `add_block`, `add_transaction`, `mine_once`, `loadblockchain`,
`create_genesis`, `on_tx_received`, `on_block_received` + новые:
`on_sync_request(from_height, max) -> list[dict]`,
`sync_info() -> {"height", "tip", "genesis"}`, `balance_key`, `balance_of`,
`next_nonce`, `verify_tx`, `IncompatibleChain`.
Глобальный `_lock` остаётся (RocksDB + вызовы из потока p2p и потока майнера).

### 5.5 Управление узлом (`node.py`)

`NodeController` — общий для headless и TUI:
`start()`, `stop()`, `start_mining()`, `stop_mining()`, `is_mining`,
`submit_transfer(wallet, receiver_hex, amount)`, `deploy(wallet, bytecode_hex)`,
`call(wallet, address_hex, args: list[int], gas)`, `balance(address_hex) -> int`,
`stats() -> dict` (height, tip, mempool, mining, mining_pending, peers, peer_id,
address, balance, blocks, mempool_txs).

**Гейт майнинга:** `start_mining()` (и `--mine`) не начинает PoW, пока не выполнена
первичная синхронизация: либо подтверждённый пир согласен по `status` (та же высота
и тот же genesis), либо истёк `SYNC_GATE_TIMEOUT = 30` секунд без пиров. В TUI
надпись «майнинг: ожидание синхронизации» до снятия гейта. `chain.mine_once(miner=...)`
дополнительно проверяет, что `block.height == вершина + 1`.

Майнинг — поток с `threading.Event`; `stats()` никогда не берёт блокировку надолго.

### 5.6 TUI (`main.py` на Textual)

`DochacoinApp`:
- шапка: peer-id, адреса, высота, хеш вершины, mempool, «майнинг: вкл/выкл»;
- `TabbedContent`: **Обзор** (таблицы пиров, последних блоков, mempool + лог),
  **Кошелёк** (адрес, баланс, форма перевода), **Контракты** (деплой байткода,
  вызов с аргументами), **Настройки** (путь к ключу, bootstrap-адрес);
- горячие клавиши: `m` — майнинг, `t` — перевод, `d` — деплой, `q` — выход;
- обновление по `set_interval(0.5)`; все действия — через `NodeController`.
- `--headless` → `p2p.start_network(...)` + поток майнера + ожидание `SIGINT`.

### 5.7 Файлы

| Файл | Ответственность |
|---|---|
| `AGENTS.md` | карта проекта, команды, правила |
| `identity.py` | ключи, адреса, подписи |
| `chain.py` | транзакции, блоки, Merkle, PoW, состояние цепи |
| `p2p.py` | libp2p-узел, топики, discovery, синхронизация |
| `bootstrap.py` | bootstrap + rendezvous сервер |
| `node.py` | `NodeController` для TUI и headless |
| `tui.py` | виджеты/экраны Textual |
| `main.py` | CLI и запуск TUI или `--headless` |
| `db.py` | + `get_schema` / `set_schema` / `read_nonce` / `write_nonce` |
| `test_*.py` | тесты по модулям |

`libp2pp2p.py` удаляется (мёртвый прототип).

### 5.8 Требования

Убрать `fastapi`, `uvicorn`, `httpx`. Добавить `libp2p>=0.8`, `textual>=8.0`,
`cryptography>=42`. `zeroconf` остаётся (mDNS внутри libp2p).

## 6. Что оставлено строителю

- Точные тексты AGENTS.md (структура задана, слова — на усмотрение).
- Оформление TUI: цвета, отступы, названия колонок (панели и действия зафиксированы).
- Механизм показа логов в TUI (логгер-хендлер в очередь или RichLog-хендлер).
