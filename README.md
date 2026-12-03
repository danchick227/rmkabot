# Telegram Group Bot (MVP)

Асинхронный Telegram-бот для больших групповых чатов на базе `aiogram 3`, `PostgreSQL` (SQLAlchemy async + pgvector) и внешнего OpenAI-совместимого LLM API.

## Возможности

- Сохранение всех текстовых сообщений групповых чатов в PostgreSQL (с изоляцией по `chat_id` и защитой от дублей).
- Ответы на упоминания (`@bot_username`, `text_mention`) и reply на сообщения бота с использованием поиска по вики.
- Команды:
  - `/start` — описание возможностей бота;
  - `/stats` — количество сохранённых сообщений и уникальных участников чата;
  - `/forget` — очистка сохранённой истории текущего чата (только для администраторов, с подтверждением по inline-кнопкам).
- RAG-хранилище EnduroWiki: страницы забираются через XWiki REST, индексируются в PostgreSQL/pgvector и автоматически обновляются.
- В индекс входят только `Main`, `meropriyatiya`, `proizvoditeli` и `uzly`; пространство `tekhnika` и служебные пространства исключены.

## Настройка Telegram-бота через @BotFather

1. Откройте [@BotFather](https://t.me/BotFather) и выполните `/newbot`.
2. Задайте имя и username бота (например, `my_group_helper_bot`), получите `BOT_TOKEN`.
3. Отключите режим приватности, чтобы бот видел все текстовые сообщения в группе:
   - Отправьте `@BotFather` команду `/setprivacy` → выберите вашего бота → **Disable**.
4. Добавьте бота в нужную группу и выдайте ему права администратора (чтобы бот мог стабильно читать сообщения и проверять права участников через `get_chat_member`).

## Конфигурация (`.env`)

Скопируйте `.env.example` в `.env` и заполните значения вручную:

```bash
cp .env.example .env
```

Основные переменные:
- `BOT_TOKEN` — токен от `@BotFather`.
- `BOT_USERNAME` — username бота без символа `@`.
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` — параметры PostgreSQL (по умолчанию `POSTGRES_HOST=db` для Docker Compose).
- `LLM_API_BASE_URL` — базовый URL OpenAI-совместимого API (например, `https://api.openai.com/v1`).
- `LLM_API_KEY` — API-ключ LLM-провайдера.
- `LLM_MODEL` — идентификатор модели (например, `gpt-4o-mini`).
- `CONTEXT_MESSAGE_LIMIT` — количество последних сообщений в контексте (по умолчанию `20`).
- `WIKI_SYNC_INTERVAL_SECONDS` — период обновления индекса (по умолчанию 900 секунд).
- `WIKI_TOP_K` — число фрагментов вики для запроса (по умолчанию 5).
- `WIKI_CANDIDATE_K` — сколько фрагментов сначала извлекать по векторам для повторного ранжирования (по умолчанию 20; минимум `WIKI_TOP_K`). Бот учитывает совпадения слов запроса в заголовках и содержимом и передаёт LLM только `WIKI_TOP_K` лучших фрагментов.
- `WIKI_EMBEDDING_BATCH_SIZE` — сколько фрагментов вики отправлять сервису эмбеддингов за запрос (по умолчанию 8). При временном сбое запрос повторяется; незагруженные страницы повторно индексируются через минуту.
- `EMBEDDINGS_URL` — адрес сервиса Text Embeddings Inference с endpoint `/embed` (в Compose задаётся автоматически).

> Файл `.env` добавлен в `.gitignore` и не должен попадать в Git.

Модель `BAAI/bge-m3` запускается только в контейнере `embeddings`; бот отправляет ему тексты по HTTP и не загружает модель локально. Сервис должен возвращать векторы размерности 1024 (при смене модели существующий индекс потребуется пересоздать). История чата временно не передаётся в контекст LLM: RAG использует только вопрос пользователя и выдержки из вики.

## Запуск через Docker Compose

Контейнер бота запускается командой `python -m bot.main` из корня `/app`.

- Запуск сервисов (`db`, `embeddings` и `bot`):
  ```bash
  docker compose up -d
  ```
- Просмотр логов бота:
  ```bash
  docker compose logs -f bot
  ```
- Остановка:
  ```bash
  docker compose down
  ```

## Тестирование

Тесты запускаются без реального Telegram и LLM (используются моки):

```bash
python -m pytest
```

Интеграционный тест ORM требует отдельной пустой PostgreSQL-базы с pgvector:

```bash
RMKABOT_TEST_DSN='postgresql://user:password@localhost:5432/test_db' pytest tests/test_db.py
```

Без `RMKABOT_TEST_DSN` этот тест пропускается. При запуске ORM создаёт недостающие таблицы и индексы в указанной базе.

## Деплой на обычный VDS (docker-compose.vds.yml)

Используйте `docker-compose.vds.yml` для стандартного деплоя без `network_mode: host`.
Контейнеры общаются через изолированную bridge-сеть `bot-net`; PostgreSQL недоступен снаружи хоста.

```bash
# Собрать и запустить
docker compose -f docker-compose.vds.yml up -d --build

# Логи бота
docker compose -f docker-compose.vds.yml logs -f bot

# Остановка с удалением контейнеров (данные сохраняются в volume)
docker compose -f docker-compose.vds.yml down
```

> **POSTGRES_HOST** в `.env` можно оставить любым — в `docker-compose.vds.yml` он переопределяется переменной среды `POSTGRES_HOST=db` (имя сервиса).
