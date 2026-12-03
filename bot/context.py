from typing import Any


def _format_author(username: str | None, full_name: str | None) -> str:
    if username:
        return username
    if full_name:
        return full_name
    return "Unknown"


def _format_llm_message(author: str, text: str) -> dict[str, str]:
    return {"role": "user", "content": f"{author}: {text}"}


async def build_context(
    db: Any,
    chat_id: int,
    limit: int,
    reply_to_message: Any | None = None,
) -> list[dict[str, str]]:
    """Build chronological LLM context for a chat, including an out-of-window reply target."""
    recent_rows = await db.get_recent_messages(chat_id=chat_id, limit=limit)
    recent_rows = [row for row in recent_rows if row.get("chat_id", chat_id) == chat_id]

    seen_ids = {row["message_id"] for row in recent_rows}
    extra_reply_row: dict | None = None

    if reply_to_message is not None:
        reply_msg_id = getattr(reply_to_message, "message_id", None)
        if reply_msg_id is not None and reply_msg_id not in seen_ids:
            db_reply = await db.get_message(chat_id=chat_id, message_id=reply_msg_id)
            if db_reply is not None and db_reply.get("chat_id", chat_id) == chat_id:
                extra_reply_row = db_reply
            else:
                reply_text = getattr(reply_to_message, "text", None)
                if reply_text and reply_text.strip():
                    from_user = getattr(reply_to_message, "from_user", None)
                    username = (
                        getattr(from_user, "username", None) if from_user else None
                    )
                    full_name = (
                        getattr(from_user, "full_name", None) if from_user else None
                    )
                    extra_reply_row = {
                        "chat_id": chat_id,
                        "message_id": reply_msg_id,
                        "username": username,
                        "full_name": full_name or "Unknown",
                        "text": reply_text,
                    }

    ordered_rows = (
        [extra_reply_row] if extra_reply_row is not None else []
    ) + recent_rows
    return [
        _format_llm_message(
            _format_author(row.get("username"), row.get("full_name")),
            row["text"],
        )
        for row in ordered_rows
    ]
