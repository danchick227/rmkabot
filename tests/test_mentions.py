from types import SimpleNamespace
from typing import Any

from bot.handlers import is_bot_addressed, is_bot_command, strip_bot_mentions


def test_strip_mention_with_emoji_before_mention():
    # "😀 " -> 😀 is 2 UTF-16 code units, space is 1 -> offset=3
    # "@mybot" -> length=6
    text = "😀 @mybot расскажи о проекте"
    entities = [SimpleNamespace(type="mention", offset=3, length=6)]

    cleaned = strip_bot_mentions(text, entities, bot_id=999, bot_username="mybot")
    assert cleaned == "😀  расскажи о проекте"


def test_strip_mention_with_multiple_emojis_and_trailing_mention():
    text = "Привет 🚀🔥 @MyBot"
    utf16_prefix = "Привет 🚀🔥 ".encode("utf-16-le")
    offset = len(utf16_prefix) // 2
    length = len("@MyBot".encode("utf-16-le")) // 2
    entities = [SimpleNamespace(type="mention", offset=offset, length=length)]

    cleaned = strip_bot_mentions(text, entities, bot_id=999, bot_username="mybot")
    assert cleaned == "Привет 🚀🔥"


def test_is_bot_addressed_by_mention_text_mention_and_reply():
    msg_mention: Any = SimpleNamespace(
        text="Привет @mybot",
        entities=[SimpleNamespace(type="mention", offset=7, length=6)],
        reply_to_message=None,
    )
    assert is_bot_addressed(msg_mention, bot_id=100, bot_username="mybot") is True

    msg_other_mention: Any = SimpleNamespace(
        text="Привет @otherbot",
        entities=[SimpleNamespace(type="mention", offset=7, length=9)],
        reply_to_message=None,
    )
    assert (
        is_bot_addressed(msg_other_mention, bot_id=100, bot_username="mybot") is False
    )

    msg_text_mention: Any = SimpleNamespace(
        text="Привет Бот",
        entities=[
            SimpleNamespace(
                type="text_mention", offset=7, length=3, user=SimpleNamespace(id=100)
            )
        ],
        reply_to_message=None,
    )
    assert is_bot_addressed(msg_text_mention, bot_id=100, bot_username="mybot") is True

    msg_reply_by_id: Any = SimpleNamespace(
        text="А подробнее?",
        entities=None,
        reply_to_message=SimpleNamespace(
            from_user=SimpleNamespace(id=100, username="wrong_name")
        ),
    )
    assert is_bot_addressed(msg_reply_by_id, bot_id=100, bot_username="mybot") is True


def test_group_command_matching():
    assert is_bot_command("/stats", "stats", "mybot") is True
    assert is_bot_command("/stats@mybot", "stats", "mybot") is True
    assert is_bot_command("/stats@MyBot", "stats", "mybot") is True
    assert is_bot_command("/stats@otherbot", "stats", "mybot") is False
    assert is_bot_command("/start@mybot", "stats", "mybot") is False
