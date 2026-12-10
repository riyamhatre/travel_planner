"""Thin OpenAI wrapper. The LLM only CHOOSES and EXPLAINS; it never supplies facts."""

from __future__ import annotations

import base64
import json

from openai import AsyncOpenAI

from .config import get_settings

_client: AsyncOpenAI | None = None


def client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(api_key=get_settings().openai_api_key)
    return _client


async def json_chat(system: str, user: str, model: str | None = None) -> dict:
    resp = await client().chat.completions.create(
        model=model or get_settings().openai_model,
        response_format={"type": "json_object"},
        temperature=0.3,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    return json.loads(resp.choices[0].message.content or "{}")


async def json_vision(system: str, prompt: str, images: list[bytes], mime: str = "image/jpeg") -> dict:
    content: list[dict] = [{"type": "text", "text": prompt}]
    for img in images:
        b64 = base64.b64encode(img).decode()
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    resp = await client().chat.completions.create(
        model=get_settings().openai_vision_model,
        response_format={"type": "json_object"},
        temperature=0,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
    )
    return json.loads(resp.choices[0].message.content or "{}")
