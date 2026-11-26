# SearXNG (web search backend)

Отдельный compose-файл для SearXNG — поискового бэкенда research-агента. Клиент:
`src/infrastructure/external_api/searxng_client.py`; вызывается инструментом
`web_search` из `src/actions/research/tools.py`.

## Запуск

```bash
cd infra/searxng
export SEARXNG_SECRET="<случайная строка>"   # обязателен
docker compose up -d
curl "http://localhost:8080/search?q=test&format=json"
```

Порт опубликован только на `127.0.0.1:8080`. Адрес для сервисов Intel задаётся
переменной `SEARXNG_BASE_URL` (по умолчанию `http://localhost:8080`).

## Конфигурация

`searxng/settings.yml`:

- `outgoing.proxies` — **шаблон**: в файле стоят плейсхолдеры
  `http://USER:PASS@proxy-host.example.com:823`. Перед запуском впиши свой
  прокси или удали секцию `proxies`, иначе запросы пойдут на несуществующий хост.
  Не коммить реальные учётные данные.
- Таймауты (`request_timeout`, `max_request_timeout`, `extra_proxy_timeout`),
  отключённые движки и включённый `yandex` подобраны под русскоязычные запросы.

Повторные попытки на стороне клиента настраиваются переменными `SEARXNG_*`
(см. `src/core/config.py`).
