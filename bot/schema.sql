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

CREATE TABLE IF NOT EXISTS wiki_chunks (
    id BIGSERIAL PRIMARY KEY,
    page_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    modified TIMESTAMPTZ NOT NULL,
    chunk_idx INT NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(1024) NOT NULL,
    UNIQUE (page_id, chunk_idx)
);

CREATE TABLE IF NOT EXISTS wiki_pages (
    page_id TEXT PRIMARY KEY,
    modified TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wiki_chunks_embedding
    ON wiki_chunks USING hnsw (embedding vector_cosine_ops);
