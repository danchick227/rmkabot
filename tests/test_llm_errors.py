import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from bot import llm
from bot.config import Settings
from bot.llm import LLMError


@pytest.mark.asyncio
async def test_llm_timeout_raises_error_and_does_not_log_key(caplog):
    secret_key = "sk-super-secret-key-12345"
    settings = Settings(
        BOT_TOKEN="t",
        BOT_USERNAME="mybot",
        LLM_API_BASE_URL="https://api.example.com/v1",
        LLM_API_KEY=secret_key,
        LLM_MODEL="gpt-4o-mini",
    )

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.side_effect = httpx.ReadTimeout("timed out")

    with caplog.at_level(logging.ERROR):
        with patch("bot.llm.httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(LLMError):
                await llm.ask([{"role": "user", "content": "hi"}], settings=settings)

    assert secret_key not in caplog.text
    assert "Authorization" not in caplog.text


@pytest.mark.asyncio
async def test_llm_http_500_raises_error_and_does_not_log_key(caplog):
    secret_key = "sk-super-secret-key-67890"
    settings = Settings(
        BOT_TOKEN="t",
        BOT_USERNAME="mybot",
        LLM_API_BASE_URL="https://api.example.com/v1",
        LLM_API_KEY=secret_key,
        LLM_MODEL="gpt-4o-mini",
    )

    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(500, text="Internal Server Error", request=request)

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = response

    with caplog.at_level(logging.ERROR):
        with patch("bot.llm.httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(LLMError):
                await llm.ask([{"role": "user", "content": "hi"}], settings=settings)

    assert secret_key not in caplog.text
    assert "500" in caplog.text
