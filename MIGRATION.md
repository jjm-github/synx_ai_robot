# Перевод на Rust: поэтапная миграция

Цель — со временем убрать Python целиком. Но не «переписать всё и потом
надеяться, что заведётся», а так, чтобы приложение работало на каждом шаге.

## Схема

```
окно (pywebview) ──► Rust gateway (axum) ──► нативные роуты в Rust
                                      └────► Python-сайдкар (всё остальное)
```

* Rust слушает публичный порт `127.0.0.1:8765+` и является единственной
  точкой входа.
* Python-бэкенд (`main.py --server-only`) живёт на внутреннем порту
  `127.0.0.1:8790+` и запускается самим Rust.
* Неперенесённые эндпоинты проксируются в Python один в один: метод, путь,
  query, тело, статус и заголовки. Поэтому `static/` менять не нужно.
* Оба процесса работают с одной SQLite-базой `data/robot.sqlite3` (WAL),
  одной схемой и одними файлами `config.json` / `bots.json` / `prompts/`.
* Если Rust-бинарника нет, `main.py` молча работает по-старому (чистый
  uvicorn + pywebview).

## Что уже в Rust

| Модуль | Python | Rust | Статус |
|---|---|---|---|
| Конфиг, bots, system prompt | `config.py` | `src/config.rs` | ✅ нативно |
| Схема и запросы SQLite | `db.py` | `src/db.rs` | ✅ нативно |
| Классификация звук/видео | `media_kind.py` | `src/media_kind.rs` | ✅ нативно |
| LLM-клиент (`/chat/completions`) | `ai.py::AIClient` | `src/ai.rs` | ✅ нативно |
| Цикл tool-calls | `chat.py` (агентская часть) | `src/agent.rs` | 🟡 готов, не подключён к UI |
| Мост «инструмент → Python» | — | `/api/_bridge/tool` | ✅ работает |
| `GET /api/health`, `/api/meta` | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/config`, `/api/bots`, `/api/system-prompt` | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/ai/test` | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/ui/zoom`, `/theme`, `/chat-panels` | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/chat/sessions`, `/messages`, `/context`, `/clear` | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/tasks` (+active, pause/resume/skip/unskip, delete, delete-done) | `server.py` | `src/api.rs` | ✅ нативно |
| `/api/log` | `server.py` | `src/api.rs` | ✅ нативно |
| `/`, `/console`, `/static/*` | `server.py` | `src/static_files.rs` | ✅ нативно |
| Чат-роутер, synx, MCP, voice, ComfyUI, pipeline, PDF | Python | — | 🔁 проксируется |

## Проверка, что интерфейс не поехал

`rust/parity.sh` поднимает Python и Rust на соседних портах и сравнивает
ответы уже перенесённых роутов: JSON — по структуре и значениям, статику и
`/` — побайтно.

```bash
cd rust && ./parity.sh
# RESULT: IDENTICAL
```

Сейчас сверяются `/api/tasks`, `/api/tasks/active`, `/api/config`, `/api/bots`,
`/api/system-prompt`, `/api/ui/*`, `/api/chat/sessions`, `/api/chat/messages`,
`/api/log`, `/api/meta` и `/`, `/console`, `/static/*`.

Важная деталь: у `serde_json` включён `float_roundtrip`. Без него числа из
`progress_json` сериализовались с потерей последних знаков, и ответ
`/api/chat/messages` отличался от Python. Не убирать.


## Как перенести следующий роут

1. Найти обработчик в `server.py`, повторить его контракт в `src/api.rs`
   (JSON-ключи — байт в байт, иначе `static/app.js` сломается).
2. Добавить запросы в `src/db.rs` по образцу `list_chat_messages`.
3. Зарегистрировать маршрут в `api::native_routes()`. Fallback-прокси
   автоматически перестанет его перехватывать.
4. Проверить: `curl` на публичный порт должен дать тот же JSON, что раньше.

Порядок по убыванию пользы:

1. `/api/agent/run` — отдать UI нативный цикл с мостом в Python-инструменты.
2. `chat.py`: разбор намерений и сборка истории; затем инструменты по одному
   переносить в Rust и перехватывать до bridge.
3. `synx.py` (HTTP-клиент), `pipeline.py` (tokio-задачи), `mcp_*` (stdio JSON-RPC).
4. Голос (`sherpa-onnx`) — последним: самая хрупкая зависимость.
5. PDF — по договорённости отложен: `reportlab` не переносится 1:1.

## Запуск

```bash
./run.sh                    # авто: Rust-шлюз, если собран, иначе Python
./run.sh --no-rust          # принудительно старый путь
./run.sh --server-only      # только Python-сервер, без окна
```

Сборка и запуск шлюза отдельно (без окна, удобно для отладки):

```bash
cd rust
cargo run -- --port 8900 --open     # сам поднимет Python-сайдкар
cargo run -- --no-sidecar --backend-url http://127.0.0.1:8790
```

Переменные окружения:

* `IIROBOT_ROOT` — корень репозитория (иначе ищется по `config.py`).
* `IIROBOT_PYTHON` — интерпретатор для сайдкара.
* `IIROBOT_NO_GATEWAY=1` — запрет рекурсии; его ставит сам Rust.
* `IIROBOT_BACKEND_TIMEOUT` — сколько секунд ждать Python (по умолчанию 90).

## Если Python-сайдкар не поднялся

Вывод Python больше не теряется: он пишется в
`data/logs/sidecar.log`, а при ошибке шлюз печатает хвост этого лога и код
выхода процесса. Типичные причины на свежей копии репозитория:

```
Traceback ... ModuleNotFoundError: No module named 'uvicorn'
```

Значит, нет `.venv` с зависимостями (он в `.gitignore`). Лечится так:

```bash
cd /путь/к/synx_ai_robot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Либо укажите готовый интерпретатор: `IIROBOT_PYTHON=/path/to/python`.
Быстрая проверка причины без пересборки Rust:

```bash
.venv/bin/python main.py --server-only --port 8790
```

## Что нужно для Windows

`rusqlite` собирает SQLite сам, TLS — `rustls`, поэтому OpenSSL не нужен.
Достаточно Rust-тулчейна с MSVC Build Tools и `cargo build --release`.
Сайдкар ищется в `.venv/Scripts/python.exe`, при отсутствии — `python`.

## Известные ограничения текущего этапа

* Окно всё ещё pywebview. Нативное окно на `wry`/`tauri` добавим, когда
  появятся dev-пакеты webkit2gtk (`libwebkit2gtk-4.1-dev`); на этой машине
  их нет, а `sudo` недоступен.
* `GET /api/health` отвечает из Rust и не включает статус Python-pipeline.
  Когда pipeline переедет — вернём полный статус.
