# Atomic Intel

Многопользовательский HTTP API для сбора и обогащения данных о компаниях и для
мониторинга лент заказов и вакансий. Основа — research-агент: LLM с
tool-calling, веб-поиском через SearXNG и чтением страниц, который заполняет
карточку организации по заданной JSON Schema. Рядом — выгрузка Яндекс.Карт,
обогащение по сайту компании, каталог фрилансеров и сервис мониторинга с
Telegram-уведомлениями.

Это публичный срез проекта. Сырые скрейпер-эндпоинты, браузер-сессии и MCP-вход в
него не входят.

## Архитектура

```mermaid
flowchart LR
    C[Клиент] -->|X-API-Key| API[FastAPI api]
    API --> R[(Redis)]
    API --> PG[(PostgreSQL)]
    R --> W[Taskiq worker]
    W --> S[SearXNG]
    W --> B[Playwright / httpx]
    W --> L[LLM, OpenAI-совместимый]
    SCH[Taskiq scheduler] -->|cron| W
    W -->|уведомления| TG[Telegram]
    BOT[aiogram-бот] --> PG
    BOT --> R
```

Сервисы в `docker-compose.yml`: `postgres`, `redis`, `api`, `worker`, `scheduler`,
`bot`. SearXNG поднимается отдельно (`infra/searxng/`).

- **API** — FastAPI (`src/api/`), Python 3.12+.
- **Очередь** — Taskiq поверх Redis: research-задачи и обход источников мониторинга.
  Состояние research-задач хранится в Redis (TTL 24 часа) с копией в JSON-файлах на томе.
- **PostgreSQL** — арендаторы и ключи (SQLAlchemy asyncio + asyncpg). Схема создаётся
  скриптом `infra/db/init.sql` при первом старте пустого тома; миграций (Alembic) нет.
- **Браузер и HTTP** — Playwright (пул браузеров) и httpx.
- **Поиск** — SearXNG. **LLM** — любой OpenAI-совместимый эндпоинт, в том числе
  локальный; арендатор может подключить свой (BYO-LLM).
- **Бот** — aiogram, администрирование арендаторов и управление мониторингом.

## Возможности

**Research-агент** (`src/actions/research/`)
- Три режима: `speed`, `balanced`, `quality` — лимиты шагов цикла, токенов и времени
  (`modes.py`: 8 / 15 / 25 шагов; дедлайн 120 / 300 / 1200 с).
- Результат — свободный текст или JSON по `output_schema`; в `org_schemas.py` и
  `org_taxonomy.py` есть схемы карточек организаций по типам.
- Прогресс отдаётся по SSE; если LLM недоступен, задача ждёт в статусе
  `queued_waiting_llm`.

**Данные**
- Яндекс.Карты: поиск организаций, отзывы, карточка организации.
- Обогащение: чистый текст сайта компании, опционально страницы «о нас» и «услуги».
- Каталог: услуги и профили kwork, фрилансеры fl.ru.

**Мониторинг заказов и вакансий** (`src/actions/monitoring/`)
- Восемь источников: `hh`, `avito`, `superjob`, `habr`, `zarplata`, `fl`, `kwork`, `youdo`.
- Плановый обход (Taskiq scheduler, по умолчанию раз в 15 минут): сбор, фильтр по
  ключевым словам, дедупликация, детали объявления, LLM-оценка по профилю в
  два контура, уведомление в Telegram с черновиком ответа.
- Цепочка запасных LLM-эндпоинтов, настройки, профиль и промпты меняются из бота
  (`/mon`, `/llm`, `/prompt`, `/profile`).

**Мультитенантность**
- Ключи API хранятся как sha256 в PostgreSQL; кроме них есть bootstrap-ключ `API_KEY`
  из окружения (его принимает API без обращения к базе).
- Две квоты в час на арендатора: `work` (запуск задач) и `read` (опрос статуса и
  стрим). При превышении — 429, в теле ответа поле `scope` показывает, какая
  исчерпана.
- Ограничение числа одновременных research-задач на арендатора.
- Чужую задачу API отдаёт как 404.

## API

Все пути, кроме `/healthz`, начинаются с `/api/v1` и требуют заголовок `X-API-Key`.
Интерактивная документация (`/docs`) и `openapi.json` в этой сборке отключены.

| Метод | Путь | Назначение | Код |
|---|---|---|---|
| GET | `/healthz` | Redis и браузерный пул, без ключа | `src/api/routers/health.py:21` |
| POST | `/api/v1/research/run` | Запустить research, 202 и `task_id` | `src/api/routers/research.py:110` |
| GET | `/api/v1/research/status/{task_id}` | Статус и результат | `src/api/routers/research.py:171` |
| GET | `/api/v1/research/stream/{task_id}` | SSE-поток прогресса | `src/api/routers/research.py:220` |
| POST | `/api/v1/enrich` | Текст сайта компании | `src/api/routers/enrichment.py:9` |
| POST | `/api/v1/yandex-maps/extract` | Поиск организаций | `src/api/routers/yandex_maps.py:29` |
| POST | `/api/v1/yandex-maps/reviews` | Отзывы организации | `src/api/routers/yandex_maps.py:61` |
| POST | `/api/v1/yandex-maps/card` | Карточка организации | `src/api/routers/yandex_maps.py:91` |
| GET | `/api/v1/monitor/sources` | Список источников | `src/api/routers/monitoring.py:23` |
| POST | `/api/v1/monitor/{source}/collect` | Свежие объявления источника | `src/api/routers/monitoring.py:29` |
| POST | `/api/v1/monitor/{source}/detail` | Детали одного объявления | `src/api/routers/monitoring.py:43` |
| POST | `/api/v1/catalog/kwork-services` | Каталог услуг kwork | `src/api/routers/catalog.py:25` |
| POST | `/api/v1/catalog/kwork-profiles` | Профили kwork | `src/api/routers/catalog.py:46` |
| POST | `/api/v1/catalog/fl-freelancers` | Фрилансеры fl.ru | `src/api/routers/catalog.py:58` |

Префиксы подключаются в `src/api/main.py:39-45`.

Пример research-запроса. `mode` — `speed`, `balanced` или `quality`; `language` —
код языка; `output_schema` необязателен.

```bash
curl -X POST http://localhost:8000/api/v1/research/run \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"query": "Стоматология «Пример», Санкт-Петербург: сайт, контакты, услуги",
       "mode": "balanced", "language": "ru"}'
# {"task_id": "...", "status": "pending", "message": "Research task queued"}

curl -H "X-API-Key: $API_KEY" http://localhost:8000/api/v1/research/status/<task_id>
curl -N -H "X-API-Key: $API_KEY" http://localhost:8000/api/v1/research/stream/<task_id>
```

Остальные примеры:

```bash
# обогащение по сайту
curl -X POST http://localhost:8000/api/v1/enrich -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com", "crawl_about": true}'

# последние объявления одного источника
curl -X POST http://localhost:8000/api/v1/monitor/hh/collect -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" -d '{"limit": 20}'
```

## Запуск

Требуются Docker и Docker Compose.

```bash
cp .env.example .env                 # задать API_KEY и POSTGRES_PASSWORD, эндпоинты LLM
cp proxies.example.txt proxies.txt   # файл монтируется в api/worker; в нём только пример формата
docker compose build
docker compose up -d
curl http://localhost:8000/healthz
```

`API_KEY` и `POSTGRES_PASSWORD` в compose обязательны: без них `docker compose` не
стартует. Для LLM нужны `ORCHESTRATION_API_BASE`, `ORCHESTRATION_API_KEY`,
`ORCHESTRATION_MODEL_NAME`. Для research нужен SearXNG (`infra/searxng/README.md`,
адрес — `SEARXNG_BASE_URL`). Для бота — `BOT_TOKEN` и `ADMIN_TG_IDS`.

> Статус проверки: сборка образа и `docker compose up` при подготовке этой версии
> **не запускались**. Проверено только, что `docker compose config` отклоняет
> конфигурацию без обязательных переменных.

## Тесты

```bash
uv sync --frozen
uv run pytest tests
```

Часть тестов использует Redis на `localhost:6379`. Результат прогона — в разделе
«Ограничения и статус».

## Эксплуатация

- **Переменные окружения** — перечислены в `.env.example` и `src/core/config.py`:
  аутентификация и PostgreSQL, Redis, эндпоинты LLM (`ORCHESTRATION_*`,
  `EXTRACTION_*`), SearXNG (`SEARXNG_*`), параметры research-агента (`RESEARCH_*`),
  мониторинг (`MONITOR_*`), квоты (`DEFAULT_TENANT_*`, `READ_QUOTA_PER_HOUR`).
- **База** — `infra/db/init.sql` применяется один раз на пустом томе. Изменения схемы
  позже вносятся вручную.
- **Здоровье** — `GET /healthz`; healthcheck задан для `api`, `postgres` и `redis`.
- **Логи** — в stdout контейнеров (`docker compose logs -f worker`).
- **Прокси** — файл `proxies.txt` (в `.gitignore`); для мониторинга прокси по
  умолчанию выключены (`MONITOR_USE_PROXY=false`).

## Ограничения и статус

- Публичный срез, не готовый продукт «из коробки». CI в репозитории нет; сборка
  образа и запуск compose при подготовке этой версии не проверялись.
- Отдельной папки `docs/` нет: описание API — в этом README и в роутерах.
- SearXNG настраивается отдельно: в `infra/searxng/searxng/settings.yml` стоят
  плейсхолдеры прокси, которые нужно заменить или убрать.
- Нагрузочные замеры в репозитории не приводятся.
- Работа источников мониторинга зависит от внешних сайтов: вёрстка меняется, адаптеры
  могут перестать работать.

### Тесты: что прогнано

Прогон `uv run pytest tests` (Python 3.12, Windows, без Docker-стека, второй прогон
с Redis в контейнере дал тот же результат):

```
=========== 38 failed, 237 passed, 16 skipped in 194.66s (0:03:14) ===========
```

CI нет, набор в таком виде не зелёный. Разбор 38 падений:

- 13 тестов обращаются к эндпоинтам, которых нет в публичном срезе
  (`/serper`, `/html-to-md` — ответ 404): тесты устарели.
- 7 тестов обогащения (`/api/v1/enrich`) мокают браузерный пул, а код ходит по сети
  через httpx: устаревшие моки.
- 14 тестов Яндекс.Карт (извлечение, отзывы): расхождение с сигнатурами и логикой
  действий (например, неизвестный аргумент `pages`): тесты отстали от кода.
- 2 теста прокси ждут файл `proxies.txt`, 1 тест `/healthz` упирается в таймаут
  на холодном старте браузерного пула: зависят от окружения.
- 1 тест статуса research (`status` остаётся `running`) — причина не выяснена.

16 тестов пропущены: нет образцов страниц для парсеров (`experiment-*/samples`),
живой smoke-тест (`MONITOR_LIVE=1`), нет `proxies.txt`.

Эти падения не исправлялись: это только классификация.


## Вклад

См. [`CONTRIBUTE.md`](CONTRIBUTE.md).

## Лицензия

MIT, см. [`LICENSE`](LICENSE).
