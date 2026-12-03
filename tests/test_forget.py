from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.types import Message

from bot.config import Settings
from bot.handlers import create_router


def _get_handler(router, name: str):
    for observer in (router.message, router.callback_query):
        for handler in observer.handlers:
            if handler.callback.__name__ == name:
                return handler.callback
    raise KeyError(f"Handler {name} not found")


@pytest.mark.asyncio
async def test_forget_denied_for_non_admin():
    db: Any = SimpleNamespace(delete_chat_messages=AsyncMock())
    settings = Settings(
        BOT_TOKEN="t",
        BOT_USERNAME="mybot",
        LLM_API_KEY="k",
        LLM_API_BASE_URL="http://x",
    )
    router = create_router(db=db, settings=settings)
    cmd_forget = _get_handler(router, "cmd_forget")

    message = SimpleNamespace(
        chat=SimpleNamespace(id=-1001, type=ChatType.SUPERGROUP),
        from_user=SimpleNamespace(id=42, is_bot=False),
        text="/forget",
        reply=AsyncMock(),
    )
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(
            return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)
        )
    )

    await cmd_forget(message, bot)

    message.reply.assert_awaited_once_with(
        "Команда только для администраторов", parse_mode=None
    )
    db.delete_chat_messages.assert_not_called()


@pytest.mark.asyncio
async def test_forget_callback_ignored_for_other_user():
    db: Any = SimpleNamespace(delete_chat_messages=AsyncMock())
    settings = Settings(
        BOT_TOKEN="t",
        BOT_USERNAME="mybot",
        LLM_API_KEY="k",
        LLM_API_BASE_URL="http://x",
    )
    router = create_router(db=db, settings=settings)
    cb_forget = _get_handler(router, "cb_forget")

    msg = MagicMock(spec=Message)
    msg.edit_text = AsyncMock()
    callback_query = SimpleNamespace(
        data="forget:confirm:-1001:42",
        from_user=SimpleNamespace(id=999),  # different user
        message=msg,
        answer=AsyncMock(),
    )
    bot = SimpleNamespace(get_chat_member=AsyncMock())

    await cb_forget(callback_query, bot)

    callback_query.answer.assert_awaited_once_with(
        "Это не ваше подтверждение", show_alert=True
    )
    db.delete_chat_messages.assert_not_called()
    msg.edit_text.assert_not_called()


@pytest.mark.asyncio
async def test_forget_callback_confirm_by_admin_deletes_only_target_chat():
    db: Any = SimpleNamespace(delete_chat_messages=AsyncMock(return_value=15))
    settings = Settings(
        BOT_TOKEN="t",
        BOT_USERNAME="mybot",
        LLM_API_KEY="k",
        LLM_API_BASE_URL="http://x",
    )
    router = create_router(db=db, settings=settings)
    cb_forget = _get_handler(router, "cb_forget")

    msg = MagicMock(spec=Message)
    msg.edit_text = AsyncMock()
    callback_query = SimpleNamespace(
        data="forget:confirm:-1001:42",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
    )
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(
            return_value=SimpleNamespace(status=ChatMemberStatus.ADMINISTRATOR)
        )
    )

    await cb_forget(callback_query, bot)

    db.delete_chat_messages.assert_awaited_once_with(-1001)
    msg.edit_text.assert_awaited_once()
    callback_query.answer.assert_awaited_once()
