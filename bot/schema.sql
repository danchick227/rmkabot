CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    username TEXT NULL,
    full_name TEXT NOT NULL,
    text TEXT NOT NULL,
    reply_to_message_id BIGINT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_messages_chat_message UNIQUE (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_created_at
    ON messages (chat_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_chat_user
    ON messages (chat_id, user_id);
