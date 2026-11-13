"""Minimal OpenAI-compatible chat client.

Speaks the subset of /v1/chat/completions that llama.cpp-family servers,
vLLM, Ollama and hosted OpenAI all implement, plus the llama.cpp-family
chat_template_kwargs.enable_thinking toggle
sent only when the config pins thinking explicitly.

Deliberately dependency-light (httpx only) and stateless: retry/backoff
here is for transient network blips; pass-level logic lives in pipeline/.
"""
from __future__ import annotations

import time

import httpx


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, provider: dict):
        self.base_url = str(provider["base_url"]).rstrip("/")
        self.api_key = provider.get("api_key") or ""
        self.model = provider.get("model")
        self.temperature = float(provider.get("temperature", 0.25))
        self.timeout = int(provider.get("timeout", 900))
        self.thinking = provider.get("thinking", None)  # None -> server default

    def chat(self, messages: list[dict], *, json_mode: bool = False,
             retries: int = 3) -> str:
        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.thinking is not None:
            body["chat_template_kwargs"] = {"enable_thinking": bool(self.thinking)}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last: Exception | None = None
        for attempt in range(retries):
            try:
                r = httpx.post(
                    f"{self.base_url}/chat/completions",
                    json=body,
                    headers=headers,
                    timeout=self.timeout,
                )
                if r.status_code == 400 and json_mode:
                    # server rejected response_format; retry without it
                    # (behavior ported from the production pipeline)
                    body.pop("response_format", None)
                    r = httpx.post(
                        f"{self.base_url}/chat/completions",
                        json=body,
                        headers=headers,
                        timeout=self.timeout,
                    )
                if r.status_code >= 400:
                    raise LLMError(f"HTTP {r.status_code}: {r.text[:400]}")
                data = r.json()
                content = data["choices"][0]["message"].get("content")
                if content is None:
                    raise LLMError("completion content was null")
                return content
            except (httpx.HTTPError, LLMError, KeyError, ValueError) as e:
                last = e
                if attempt < retries - 1:
                    time.sleep(2 * (attempt + 1))
        raise LLMError(f"chat failed after {retries} attempts: {last}")
