# Режим «бот в synx» — воркер

Робот может работать как пользователь synx: ему пишут в личный чат, он
отвечает и выполняет действия в проекте. Логика ответов не дублируется —
воркер передаёт текст локальному чат-движку робота (те же 57 инструментов,
тот же агент).

Контракт со стороны сервера описан отдельно:
`/home/jaroslav/Dev/synx_engine/BOT_WORKER_TASK.md`.

## Два режима запуска

| | Локальный (как раньше) | Воркер synx |
|---|---|---|
| Команда | `./run.sh` | `./run_worker.sh` |
| Окно | есть (pywebview) | нет, headless |
| Точка входа | `main.py` → Rust-шлюз | `bot_worker.py` |
| Порт | 8765+ (динамический) | 8770 (по умолчанию) |
| Входящие | UI на localhost | push/pull из synx_engine |
| Конфиг | `config.json` | `data/bot_worker.json` |

Это **разные процессы**, а не флаг одной программы: режим определяется тем,
что вы запускаете. Локальный режим не изменился.

Переключение и включение:

```bash
./run_worker.sh --check      # проверить synx/движок и выйти
./run_worker.sh --enable     # включить воркер в конфиге (и выйти)
./run_worker.sh --disable    # выключить воркер
./run_worker.sh              # запустить
```

Если `enabled=false`, воркер при старте просто пишет причину и выходит.

Оба режима могут работать **одновременно**: у них общая SQLite (WAL), а
диалоги бота лежат в отдельных сессиях `synx:*` и не мешают локальным.
Если воркеру нужна изоляция (например, на muzzy), задайте свой
`IIROBOT_DATA_DIR` — тогда базы и история не пересекаются.

На одной машине воркер при старте переиспользует уже запущенный движок
(обычно сайдкар шлюза на 8790). Отдельный движок он поднимает только если
никого нет на `engine.url`.

Для push с сервера `worker.public_url` должен быть доступен из synx_engine.
Если машина за NAT — оставьте `public_url` пустым и работайте через pull
(`poll.enabled = true`).

## muzzy → VPS: туннели и systemd (три инстанса)

На muzzy пользовательские юниты с `autossh -R` на VPS (`synx-web-tunnel`,
`comfy-tunnel`, `synx-ssh-tunnel` и т.д.). Бот-воркеры сделаны так же:

| Файл | Что |
|---|---|
| `deploy/systemd/iirobot-bot@.service` | шаблон воркера, `%i` = инстанс |
| `deploy/systemd/iirobot-bot-tunnel.service` | VPS :8770 → muzzy :8770 (synks.ru) |
| `deploy/systemd/iirobot-bot-bbm-tunnel.service` | VPS :8771 → muzzy :8771 (bbm) |
| `deploy/systemd/install-user-units.sh` | установка/удаление |

Инстансы и порты:

| Инстанс | Каталог данных | Воркер | Движок | Туннель |
|---|---|---|---|---|
| `synks.ru` | `data-bots/synks.ru/` | 8770 | 8790 | VPS:8770 |
| `bbm.synks.ru` | `data-bots/bbm.synks.ru/` | 8771 | 8791 | VPS:8771 |
| `synks.pro` (dev) | `data-bots/synks.pro/` | 8772 | 8792 | не нужен (движок на muzzy) |

В каждом каталоге: `config.json` (свой `synx.base_url`), `bots.json`,
`bot_worker.json` (Bearer-токен), локальная SQLite, логи.

Установка и управление:

```bash
./deploy/systemd/install-user-units.sh            # туннели + все воркеры
./deploy/systemd/install-user-units.sh --no-worker # только туннели
./deploy/systemd/install-user-units.sh --remove    # удалить

systemctl --user status iirobot-bot@synks.ru
systemctl --user restart iirobot-bot@bbm.synks.ru
systemctl --user disable --now iirobot-bot@synks.pro
journalctl --user -u iirobot-bot@synks.ru -f
```

Адреса для `synx_engine` (с точки зрения сервера): `http://127.0.0.1:8770`,
`:8771`; для dev-движка на muzzy — `http://127.0.0.1:8772`.

## Схема

```
пользователь synx ──DM──► synx_engine ──push (HMAC)──► bot_worker.py (muzzy)
        ▲                                            │        │
        └──────────── DM-ответ (Bearer) ◄────────────┘        │
                                                             ▼
                                              main.py --server-only (инструменты)
                                                             │
                                                    X-Bot-Dialog — движок выполняет
                                                    действия от имени пользователя
```

## Что делает воркер

- принимает push `POST /synx/inbox` с HMAC-подписью; при недоступности —
  забирает очередь сам (`GET /api/bots/inbox`);
- дедуплицирует по `message.id`, переживает перезапуск (локальная очередь
  в `data/bot_worker.sqlite3`);
- скачивает вложения (картинки идут в модель как референсы, остальные —
  как локальные пути для инструментов);
- держит **отдельную сессию чата на каждого пользователя synx**
  (`synx:<бот>:<user_id>`), поэтому история и память у всех свои;
- отправляет «печатает…» и редкие промежуточные статусы;
- режет длинный ответ на сообщения, отправляет сгенерированные файлы;
- продлевает токен диалога, шлёт heartbeat, чистит свою историю по
  `retention.days` (то же, что история чатов).

Действия в synx выполняются **от имени пользователя**: токен диалога
прокидывается в чат-движок (`delegation` → `X-Bot-Dialog`), а движок
проверяет права именно этого человека.

## Что умеет и чего не умеет бот

**Умеет (от имени пользователя, с его правами):**

- искать новые комментарии и упоминания за период — `synx_new_comments`;
  отдаёт полный текст, автора, время и **готовую ссылку** на комментарий;
- цитировать комментарий и давать ссылки на версии (`pretty_url` из API),
  сущности, задачи и комментарии — `synx_link`;
- создавать сущности и задачи в проекте — `synx_create_entity`,
  `synx_create_task`;
- отвечать в комментариях сущности/задачи — `synx_entity_comment`,
  `synx_task_comment`;
- публиковать **текст** версией под задачей — `publish_text_document`;
- показывать картинки в чате — `chat_show_image` (ссылка synx, http(s)
  или файл из `data/`), воркер скачивает и прикладывает к сообщению;
- читать проекты, шоты, задачи, версии, статистику.

**Не умеет (и не увидит этих инструментов):**

- ComfyUI и любые генерации (картинки, видео, воркфлоу, очереди);
- shell/ffmpeg, запись и удаление файлов, MCP, открытие браузера;
- удаление сущностей/задач/версий, смену ролей, правку сущностей;
- медиа-публикации и PDF-сборки.

Политика применяется дважды: модель не получает запрещённые схемы, а
`_execute_tool` отказывает, даже если модель вызовет их «по памяти»
(`bot_policy.py`).

## Память диалога

У каждого пользователя synx своя сессия `synx:<бот>:<user_id>` и своя
история в `chat_messages`. Дополнительно работает сводка:

- когда непережатых сообщений становится больше `summarize_after`, старая
  часть (кроме последних `keep_recent`) уходит в LLM-суммаризацию;
- сводка хранится в `bot_memory` и подставляется в контекст как
  «Память диалога»;
- настройки — секция `bot_memory` в `config.json` робота.

## Видимость бота

По умолчанию бот **виден всем** пользователям инстанса и любой может открыть
с ним личный чат (`bot_configs.settings.visibility = "all"`). Ограничение
«только избранные» — отдельный режим `selected` с allow-list на стороне
`synx_engine`; воркер об этом ничего не знает и не фильтрует.

`p.robot` уже существует на всех трёх инстансах (`synks.ru`, `bbm.synks.ru`,
`synks.pro`), роль `supervizor`, `users.bot = true`, пароль — как в
`config.json`. Для каждого инстанса воркеру нужен свой `synx.base_url` и
свой Bearer-токен этого пользователя.

## Онлайн-статус

Бот виден online, пока жив хотя бы один его процесс:

- **воркер** шлёт heartbeat каждые 20 секунд (TTL на сервере 2 минуты);
- **локальное окно робота** отправляет `POST /api/bots/presence` каждые
  25 секунд (`presence.py`), поэтому `p.robot` online и без воркера.

Настройка в `config.json`:

```json
"presence": {"enabled": true, "interval_sec": 25, "source": "desktop"}
```

Пока движок не знает endpoint (404/405), робот молчит и проверяет редко;
после обновления `synx_engine` статус начнёт работать без перезапуска окна.
Задание для движка: `synx_engine/BOT_ONLINE_TASK.md`.

Монитор показывает два статуса: **процесс** (health воркера) и **synx**
(online по данным инстанса).

## Монитор (GUI)

`monitor.py` + `monitor_web/` — кросс-платформенное окно (pywebview) с
реальным временем: воркеры, пользователи, сессии, расход токенов.

```bash
./run_monitor.sh                 # окно
./run_monitor.sh --server-only   # сервис без окна (порт 8780)
./run_monitor.sh --data /path/to/data-bots
```

Что показывает:

- **Воркеры** — инстанс, бот, online, pending, сессии, токены за сегодня и
  всего, последняя активность, модель.
- **Пользователи** — кто писал боту: сообщения, токены, последняя
  активность. Клик по пользователю фильтрует сессии.
- **Сессии** — каждый диалог пользователя с роботом; кнопка «Окно»
  открывает отдельное окно с перепиской, токенами по сообщениям и сводкой
  памяти.
- **Токены по дням** — вход/выход за последние две недели.
- **Настройки** — провайдер, модель, ключ, temperature, max_tokens и
  timeout **для каждого инстанса отдельно** (пишется в его
  `data-bots/<инстанс>/config.json`), с опцией сразу перезапустить
  `iirobot-bot@<инстанс>.service`.

Данные читаются локально из `data-bots/*/{bot_worker,robot}.sqlite3`,
статус воркера — из его `/health`, имена пользователей — из
`/api/presence/users` инстанса (Bearer-токен бота).

## Картинки: приём и поиск в интернете

- **Присланные картинки** — воркер скачивает вложения-изображения из DM,
  передаёт движку как `image_url` (vision текущей модели), модель описывает,
  что на них изображено, и может использовать как референс.
- **Поиск картинок** — инструмент `web_image_search` (Bing Images, без
  ключа): возвращает `image_url`, `thumbnail_url`, `source_url`, `title`.
  Модель выбирает 1–3 результата и вызывает `chat_show_image` (передаёт
  `source`, `caption`, `referer`, `thumbnail`).
- **Показ в чате** — воркер скачивает картинку с браузерными заголовками
  (до 25 МБ, только `image/*`); если полная ссылка отказывает (403/таймаут),
  пробует без Referer и затем `thumbnail_url`; отправляет как вложение DM.
  В локальном окне `chat_show_image` добавляет картинку в `generated`.

Доступно и в режиме бота, и в обычном локальном чате.

## Провайдер и API — у каждого воркера свои

У каждого инстанса свой каталог `data-bots/<инстанс>/` и свой
`config.json`, поэтому LLM-провайдер, модель, ключ и лимиты задаются
независимо — правка одного воркера не влияет на остальные.

```bash
.venv/bin/python tools/bot_instances.py list
.venv/bin/python tools/bot_instances.py show bbm.synks.ru
.venv/bin/python tools/bot_instances.py set-ai bbm.synks.ru \
    --base-url https://api.openai.com/v1 \
    --model gpt-4.1-mini --api-key sk-...
systemctl --user restart iirobot-bot@bbm.synks.ru
```

Для synx инструменты ходят по Bearer-токену из `synx.token` (в конфиге
инстанса), а не по паролю/cookie: cookie-сессия к bbm за Cloudflare из
muzzy зависает, Bearer отвечает сразу. Токен задаётся так:

```bash
.venv/bin/python tools/bot_instances.py set-synx bbm.synks.ru --token <...>
```

В `synx.py` включён IPv4-first: `getaddrinfo` для Cloudflare возвращает AAAA
первым, а на muzzy IPv6 не работает — иначе HTTPS висит до таймаута.

## Одно сообщение и кнопка Stop

На один ход робот отправляет **одно** сообщение и редактирует его
(`PATCH /api/direct/messages/{id}`):

- пока думает — в нём строки этапов `*Анализирую запрос…*`, `*Ищу данные…*`
  (курсив; движок рисует их мелким серым) — по строке на новый этап;
- по завершении то же сообщение заменяется итоговым ответом;
- если движок ещё не умеет control/Stop (404/405 на `/control`), строки
  идут без звёздочек, а `*Остановлено.*` включается после обновления.

Кнопка **Stop** в чате прерывает ход: UI вызывает
`POST /api/bots/direct/{bot_id}/stop`, движок поднимает флаг, воркер
опрашивает `GET /api/bots/dialogs/{dialog_id}/control` (раз в секунду),
останавливает локальное задание `/api/chat/jobs/{id}/stop` и оставляет в
сообщении `*Остановлено.*`. Договор с движком:
`synx_engine/BOT_STOP_TASK.md`.

Старый `dialog.ack_message` больше не используется.

## Конфиг

Файл `data/bot_worker.json` создаётся при первом запуске:

```json
{
  "synx": {
    "base_url": "https://synks.ru",
    "token": "<bearer-токен бота>",
    "login": "", "password": "",
    "verify_tls": true
  },
  "bot": {"id": "<user_id бота>", "short_name": "p.robot.colossus"},
  "worker": {
    "id": "", "secret": "",
    "kind": "push",
    "listen_host": "0.0.0.0",
    "listen_port": 8770,
    "public_url": "http://muzzy:8770"
  },
  "engine": {"url": "http://127.0.0.1:8790", "spawn": true},
  "poll": {"enabled": true, "interval_sec": 3, "limit": 20},
  "dialog": {
    "session_prefix": "synx:",
    "inject_context": true,
    "ack_message": true,
    "ack_text": "Принял, работаю…",
    "progress": true,
    "progress_every_sec": 25,
    "max_reply_chars": 3500,
    "max_job_sec": 3600
  },
  "retention": {"days": 14}
}
```

`worker.id`/`worker.secret` приходят от движка при регистрации и
сохраняются автоматически. Если `public_url` пуст, регистрация не
делается — остаётся только pull-режим (для машин за NAT).

`engine.spawn = true` — воркер сам поднимет `main.py --server-only`, если
движок не запущен.

## Запуск

```bash
# проверить связь (synx, движок, очередь)
.venv/bin/python bot_worker.py --check

# рабочий запуск
./run_worker.sh
```

systemd (пример):

```ini
[Unit]
Description=iiRobot synx bot worker
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/synx_ai_robot
ExecStart=/opt/synx_ai_robot/run_worker.sh
Restart=always
RestartSec=5
Environment=IIROBOT_DATA_DIR=/var/lib/iirobot

[Install]
WantedBy=multi-user.target
```

Логи: `data/logs/bot_worker.log`, движок — `data/logs/engine.log`.

## Локальная проверка без synx

```bash
# 1. заглушка synx и заглушка движка
.venv/bin/python tools/mock_synx_bot.py --port 8899 \
    --worker-url http://127.0.0.1:8771 --secret test-secret &
.venv/bin/python tools/stub_chat_engine.py --port 8792 &

# 2. конфиг (см. выше): synx.base_url=http://127.0.0.1:8899,
#    token=test-bot-token, worker.listen_port=8771,
#    engine.url=http://127.0.0.1:8792, engine.spawn=false

# 3. воркер
.venv/bin/python bot_worker.py --config /tmp/bot_worker_test.json

# 4. «пользователь написал боту»
curl -X POST http://127.0.0.1:8899/admin/dm \
     -H 'Content-Type: application/json' -d '{"body":"привет"}'

# 5. ответы бота
curl http://127.0.0.1:8899/admin/replies
```

Проверено: push с HMAC, регистрация и heartbeat, «печатает…», ответ через
реальный чат-движок и LLM, отдельная сессия на пользователя,
прокидывание `X-Bot-Dialog` до HTTP-клиента synx.

## Ограничения текущей версии

- Один воркер обслуживает одного бота (несколько — через привязку на сервере).
- Настройки allow-list, лимитов и адреса воркера живут в `synx_engine`
  (см. задание), а не в роботе.
- Суммаризации старой истории пока нет: сессия растёт, ограничение —
  контекст модели. Следующий шаг.
- Индикатор «печатает…» появится в UI после доработки движка.
- Опасные инструменты (`run_shell`, запись в ФС, публикации) пока доступны
  боту так же, как в обычном чате; ограничения — следующий шаг.
