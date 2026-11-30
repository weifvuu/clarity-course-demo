from typing import Protocol

import httpx

from .config import Settings


SYSTEM_PROMPT = """Ты полезный AI-ассистент.
Отвечай пользователю понятно, по существу и на языке его сообщения.
Если не уверен в факте, не выдумывай информацию."""


class LLMClient(Protocol):
    async def reply(self, messages: list[dict[str, str]]) -> str: ...


class OpenAICompatibleClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def reply(self, messages: list[dict[str, str]]) -> str:
        if not self.settings.openai_api_key:
            raise RuntimeError("LLM API key is not configured")
        payload = {
            "model": self.settings.openai_model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "temperature": 0.4,
        }
        headers = {"Authorization": f"Bearer {self.settings.openai_api_key}"}
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                f"{self.settings.llm_base_url.rstrip('/')}/chat/completions",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
        return data["choices"][0]["message"]["content"].strip()
