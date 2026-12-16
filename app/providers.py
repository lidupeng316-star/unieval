"""OpenAI-compatible provider abstraction.

One code path for Ollama (local), Zhipu GLM, SiliconFlow and Alibaba Bailian.
API keys are read from environment variables only and never returned by the API.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import httpx


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key_env: str | None = None
    default_api_key: str | None = None

    @property
    def api_key(self) -> str | None:
        if self.api_key_env and os.getenv(self.api_key_env):
            return os.getenv(self.api_key_env)
        return self.default_api_key

    @property
    def configured(self) -> bool:
        # Ollama needs no real key; cloud providers need their env key.
        return bool(self.api_key)

    def public_dict(self) -> dict:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_env": self.api_key_env,
            "configured": self.configured,
        }


def get_provider_configs() -> dict[str, ProviderConfig]:
    return {
        "ollama_local": ProviderConfig(
            name="ollama_local",
            base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/"),
            model=os.getenv("OLLAMA_MODEL", "qwen3:8b"),
            api_key_env=None,
            default_api_key="ollama",
        ),
        "zhipu": ProviderConfig(
            name="zhipu",
            base_url=os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4").rstrip("/"),
            model=os.getenv("ZHIPU_MODEL", "glm-4-flash"),
            api_key_env="ZHIPU_API_KEY",
        ),
        "siliconflow": ProviderConfig(
            name="siliconflow",
            base_url=os.getenv("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/"),
            model=os.getenv("SILICONFLOW_MODEL", "Qwen/Qwen3-8B"),
            api_key_env="SILICONFLOW_API_KEY",
        ),
        "bailian": ProviderConfig(
            name="bailian",
            base_url=os.getenv(
                "DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
            ).rstrip("/"),
            model=os.getenv("DASHSCOPE_MODEL", "qwen-turbo"),
            api_key_env="DASHSCOPE_API_KEY",
        ),
    }


class OpenAICompatibleProvider:
    def __init__(self, config: ProviderConfig, timeout: float = 60.0):
        self.config = config
        self.timeout = timeout

    async def chat(self, messages: list[dict], *, model: str | None = None,
                   temperature: float = 0.0, response_format: dict | None = None) -> dict:
        if not self.config.configured:
            raise ProviderError(
                f"provider {self.config.name} is not configured: set {self.config.api_key_env}"
            )
        payload: dict = {
            "model": model or self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if response_format:
            payload["response_format"] = response_format
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        url = f"{self.config.base_url}/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=self.timeout,
                                         trust_env=self.config.name != "ollama_local") as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"provider {self.config.name} request failed: {exc}") from exc
        if resp.status_code >= 400:
            # Never echo request headers / keys; body is truncated provider error text.
            raise ProviderError(
                f"provider {self.config.name} HTTP {resp.status_code}: {resp.text[:500]}"
            )
        data = resp.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"provider {self.config.name} returned unexpected shape") from exc
        return {
            "content": content,
            "model": data.get("model", payload["model"]),
            "usage": data.get("usage") or {},
            "raw": data,
        }
