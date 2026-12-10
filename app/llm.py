"""Shared chat-completion client for the agent nodes (routing, rewriting, RAG synthesis).

Raw OpenAI SDK against an OpenRouter-compatible endpoint, mirroring app/rag/embeddings.py --
no LangChain chat-model integration is installed (only langchain-core/langgraph), so routing
and generation share this one thin wrapper instead of pulling in a new network dependency.
"""
from __future__ import annotations

import json
import logging
import os
import re

from openai import OpenAI, OpenAIError

logger = logging.getLogger(__name__)

_CHAT_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/auto")
_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise RuntimeError("OPENROUTER_API_KEY is not set; required to call the chat model")
        _client = OpenAI(api_key=api_key, base_url=_BASE_URL)
    return _client


def chat(messages: list[dict], temperature: float = 0.0) -> str:
    """Plain text completion."""
    client = _get_client()
    try:
        resp = client.chat.completions.create(model=_CHAT_MODEL, messages=messages, temperature=temperature)
    except OpenAIError as exc:
        logger.error("chat completion failed via %s: %s", _CHAT_MODEL, exc)
        raise RuntimeError(f"chat completion failed using model '{_CHAT_MODEL}': {exc}") from exc
    return resp.choices[0].message.content or ""


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def chat_json(messages: list[dict], default: dict) -> dict:
    """Completion where the model is instructed to reply with JSON only. Tolerant of models that
    wrap the JSON in prose or a code fence; falls back to `default` (never raises into the caller,
    since a flaky classification should degrade to a safe default, not crash the turn)."""
    client = _get_client()
    try:
        resp = client.chat.completions.create(
            model=_CHAT_MODEL,
            messages=messages,
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content or ""
    except OpenAIError as exc:
        logger.warning("chat_json structured call failed via %s: %s; retrying without json_object mode", _CHAT_MODEL, exc)
        try:
            raw = chat(messages, temperature=0.0)
        except Exception:
            logger.exception("chat_json fallback also failed")
            return default
    except Exception:
        logger.exception("chat_json call failed unexpectedly")
        return default

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = _JSON_BLOCK_RE.search(raw)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        logger.warning("chat_json: could not parse JSON from model output, using default. raw=%r", raw[:300])
        return default
