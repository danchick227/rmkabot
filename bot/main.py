import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher

from bot.config import get_settings
from bot.db import Database
from bot.handlers import create_router
from bot.wiki import WikiRAG

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Prevent httpx from logging sensitive URLs/headers at INFO level
logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


def _validate_settings() -> tuple[str, str, str]:
    settings = get_settings()
    if not settings.BOT_TOKEN:
        logger.error(
            "BOT_TOKEN is empty. Set BOT_TOKEN in .env before starting the bot."
        )
        sys.exit(1)
    if not settings.BOT_USERNAME:
        logger.error(
            "BOT_USERNAME is empty. Set BOT_USERNAME in .env before starting the bot."
        )
        sys.exit(1)
    if not settings.LLM_API_KEY or not settings.LLM_API_BASE_URL:
        logger.error(
            "LLM_API_KEY or LLM_API_BASE_URL is empty. "
            "Set both in .env before starting the bot."
        )
        sys.exit(1)
    return settings.BOT_TOKEN, settings.BOT_USERNAME, settings.LLM_MODEL


async def run_bot() -> None:
    """Initialize DB pool, register routers, and start long polling."""
    settings = get_settings()
    _validate_settings()

    db = Database(settings.postgres_dsn)
    await db.connect()

    wiki = WikiRAG(db, settings) if settings.WIKI_ENABLED else None
    stop_sync = asyncio.Event()
    sync_task = asyncio.create_task(wiki.run(stop_sync)) if wiki is not None else None

    bot = Bot(token=settings.BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(create_router(db=db, settings=settings, wiki=wiki))

    logger.info("Starting bot polling for @%s", settings.BOT_USERNAME)
    try:
        await dp.start_polling(
            bot,
            allowed_updates=["message", "callback_query"],
        )
    finally:
        if sync_task is not None:
            stop_sync.set()
            await sync_task
        await bot.session.close()
        await db.close()


def main() -> None:
    try:
        asyncio.run(run_bot())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")


if __name__ == "__main__":
    main()
