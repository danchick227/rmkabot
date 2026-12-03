import asyncio
import logging
from collections.abc import Sequence
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import BaseFilter
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot import llm
from bot.config import Settings
from bot.db import Database
from bot.llm import LLMError
from bot.wiki import WikiRAG

logger = logging.getLogger(__name__)

MAX_TELEGRAM_MESSAGE_LENGTH = 4096
LLM_FALLBACK_REPLY = "Не смог ответить, попробуй позже"


def is_bot_command(text: str | None, command: str, bot_username: str) -> bool:
    """Match /cmd or /cmd@bot_username (case-insensitive), ignoring other bots."""
    if not text:
        return False
    token = text.strip().split(maxsplit=1)[0]
    if not token.startswith("/"):
        return False
    parts = token[1:].split("@", maxsplit=1)
    if parts[0].lower() != command.lower():
        return False
    if len(parts) == 2:
        expected_username = bot_username.lstrip("@").lower()
        return bool(expected_username) and parts[1].lower() == expected_username
    return True


class GroupCommandFilter(BaseFilter):
    """Filter for group commands supporting /cmd and /cmd@bot_username."""

    def __init__(self, command: str, bot_username: str) -> None:
        self.command = command
        self.bot_username = bot_username

    async def __call__(self, message: Message) -> bool:
        if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
            return False
        if message.from_user is None or message.from_user.is_bot:
            return False
        return is_bot_command(message.text, self.command, self.bot_username)


def _utf16_slice(text: str, offset: int, length: int) -> str:
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode(
        "utf-16-le", errors="ignore"
    )


def is_bot_addressed(message: Message, bot_id: int, bot_username: str) -> bool:
    """Return True if the bot is mentioned via entity or replied to by ID."""
    reply_to = getattr(message, "reply_to_message", None)
    if reply_to is not None:
        reply_user = getattr(reply_to, "from_user", None)
        if reply_user is not None and getattr(reply_user, "id", None) == bot_id:
            return True

    text = getattr(message, "text", None)
    entities = getattr(message, "entities", None)
    if not text or not entities:
        return False

    target_mention = f"@{bot_username.lstrip('@').lower()}"
    for entity in entities:
        etype = getattr(entity, "type", None)
        if etype == "mention":
            slice_text = _utf16_slice(text, entity.offset, entity.length)
            if slice_text.lower() == target_mention:
                return True
        elif etype == "text_mention":
            user = getattr(entity, "user", None)
            if user is not None and getattr(user, "id", None) == bot_id:
                return True

    return False


def strip_bot_mentions(
    text: str,
    entities: Sequence[Any] | None,
    bot_id: int,
    bot_username: str,
) -> str:
    """Remove bot mention ranges using UTF-16 code unit offsets and strip edges."""
    if not text or not entities:
        return text.strip() if text else ""

    encoded = text.encode("utf-16-le")
    target_mention = f"@{bot_username.lstrip('@').lower()}"
    ranges_to_remove: list[tuple[int, int]] = []

    for entity in entities:
        etype = getattr(entity, "type", None)
        offset = getattr(entity, "offset", 0)
        length = getattr(entity, "length", 0)
        start_byte = offset * 2
        end_byte = (offset + length) * 2

        if etype == "mention":
            slice_text = encoded[start_byte:end_byte].decode(
                "utf-16-le", errors="ignore"
            )
            if slice_text.lower() == target_mention:
                ranges_to_remove.append((start_byte, end_byte))
        elif etype == "text_mention":
            user = getattr(entity, "user", None)
            if user is not None and getattr(user, "id", None) == bot_id:
                ranges_to_remove.append((start_byte, end_byte))

    if not ranges_to_remove:
        return text.strip()

    for start_byte, end_byte in sorted(ranges_to_remove, reverse=True):
        encoded = encoded[:start_byte] + encoded[end_byte:]

    return encoded.decode("utf-16-le").strip()


async def send_safe_reply(message: Message, text: str) -> None:
    """Send a plain-text reply truncated to 4096 chars with TelegramRetryAfter handling."""
    truncated = text[:MAX_TELEGRAM_MESSAGE_LENGTH]
    try:
        await message.reply(truncated, parse_mode=None)
    except TelegramRetryAfter as exc:
        logger.warning(
            "Telegram rate limit hit, retrying after %s seconds.", exc.retry_after
        )
        await asyncio.sleep(exc.retry_after)
        try:
            await message.reply(truncated, parse_mode=None)
        except TelegramAPIError as retry_exc:
            logger.error("Failed to send reply after retry: %s", retry_exc)
    except TelegramAPIError as exc:
        logger.error("Failed to send Telegram reply: %s", exc)


async def _is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
    return member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR)


def create_router(
    db: Database, settings: Settings, wiki: WikiRAG | None = None
) -> Router:
    """Create and configure the aiogram router with all group handlers."""
    router = Router()

    @router.message(GroupCommandFilter("start", settings.BOT_USERNAME))
    async def cmd_start(message: Message) -> None:
        text = (
            "Привет! Я ассистент группового чата.\n"
            "Я запоминаю текстовые сообщения в группе и отвечаю, когда меня упоминают "
            f"(@{settings.BOT_USERNAME}) или отвечают на моё сообщение.\n\n"
            "Команды:\n"
            "/stats — статистика сохранённых сообщений чата\n"
            "/forget — очистить историю сообщений этого чата (только для администраторов)"
        )
        await send_safe_reply(message, text)

    @router.message(GroupCommandFilter("stats", settings.BOT_USERNAME))
    async def cmd_stats(message: Message) -> None:
        total, unique_users = await db.get_stats(message.chat.id)
        await send_safe_reply(
            message,
            f"Статистика чата:\nСообщений: {total}\nУникальных участников: {unique_users}",
        )

    @router.message(GroupCommandFilter("forget", settings.BOT_USERNAME))
    async def cmd_forget(message: Message, bot: Bot) -> None:
        if message.from_user is None:
            return
        try:
            is_admin = await _is_chat_admin(bot, message.chat.id, message.from_user.id)
        except TelegramAPIError as exc:
            logger.error("Failed to check admin status: %s", exc)
            await send_safe_reply(message, "Не удалось проверить права администратора.")
            return

        if not is_admin:
            await send_safe_reply(message, "Команда только для администраторов")
            return

        chat_id = message.chat.id
        initiator_id = message.from_user.id
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Подтвердить",
                        callback_data=f"forget:confirm:{chat_id}:{initiator_id}",
                    ),
                    InlineKeyboardButton(
                        text="Отмена",
                        callback_data=f"forget:cancel:{chat_id}:{initiator_id}",
                    ),
                ]
            ]
        )
        await message.reply(
            "Удалить всю сохранённую историю сообщений этого чата?",
            parse_mode=None,
            reply_markup=keyboard,
        )

    @router.callback_query(F.data.startswith("forget:"))
    async def cb_forget(callback_query: CallbackQuery, bot: Bot) -> None:
        data = callback_query.data or ""
        parts = data.split(":")
        if len(parts) != 4:
            await callback_query.answer()
            return

        _, action, chat_id_str, initiator_id_str = parts
        try:
            chat_id = int(chat_id_str)
            initiator_id = int(initiator_id_str)
        except ValueError:
            await callback_query.answer()
            return

        if callback_query.from_user.id != initiator_id:
            await callback_query.answer("Это не ваше подтверждение", show_alert=True)
            return

        try:
            is_admin = await _is_chat_admin(bot, chat_id, callback_query.from_user.id)
        except TelegramAPIError as exc:
            logger.error("Failed to re-check admin status in callback: %s", exc)
            await callback_query.answer("Не удалось проверить права", show_alert=True)
            return

        if not is_admin:
            await callback_query.answer(
                "Команда только для администраторов", show_alert=True
            )
            return

        if action == "confirm":
            deleted_count = await db.delete_chat_messages(chat_id)
            if isinstance(callback_query.message, Message):
                await callback_query.message.edit_text(
                    f"История чата очищена. Удалено записей: {deleted_count}.",
                    parse_mode=None,
                )
            await callback_query.answer()
        elif action == "cancel":
            if isinstance(callback_query.message, Message):
                await callback_query.message.edit_text(
                    "Очистка истории отменена.",
                    parse_mode=None,
                )
            await callback_query.answer()
        else:
            await callback_query.answer()

    @router.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
    async def handle_group_message(message: Message, bot: Bot) -> None:
        if message.from_user is None or message.from_user.is_bot:
            return
        if not message.text or not message.text.strip():
            return

        reply_to_id = (
            message.reply_to_message.message_id
            if message.reply_to_message is not None
            else None
        )

        try:
            await db.save_message(
                chat_id=message.chat.id,
                message_id=message.message_id,
                user_id=message.from_user.id,
                username=message.from_user.username,
                full_name=message.from_user.full_name,
                text=message.text,
                reply_to_message_id=reply_to_id,
                created_at=message.date,
            )
        except Exception:
            logger.exception(
                "Failed to save message %s in chat %s",
                message.message_id,
                message.chat.id,
            )

        if not is_bot_addressed(message, bot.id, settings.BOT_USERNAME):
            return

        query = strip_bot_mentions(
            message.text,
            message.entities,
            bot.id,
            settings.BOT_USERNAME,
        )

        try:
            # Chat-history RAG/context temporarily disabled; retain chat storage and /forget.
            # context_messages = await build_context(db, message.chat.id, settings.CONTEXT_MESSAGE_LIMIT,
            #                                        message.reply_to_message)
            context_messages = []
            if wiki is not None and query:
                try:
                    matches = await wiki.search(query)
                except Exception:
                    logger.exception("Wiki search failed")
                    matches = []
                if matches:
                    sources = "\n\n".join(
                        f"[{i}] {match['title']} ({match['url']})\n{match['content']}"
                        for i, match in enumerate(matches, 1)
                    )
                    context_messages.append(
                        {
                            "role": "system",
                            "content": "Выдержки из EnduroWiki:\n" + sources,
                        }
                    )
            context_messages.append({"role": "user", "content": query or message.text})
            answer = await llm.ask(context_messages, settings=settings)
        except LLMError:
            await send_safe_reply(message, LLM_FALLBACK_REPLY)
            return
        except Exception:
            logger.exception(
                "Unexpected error while handling bot mention in chat %s",
                message.chat.id,
            )
            await send_safe_reply(message, LLM_FALLBACK_REPLY)
            return

        await send_safe_reply(message, answer)

    return router
