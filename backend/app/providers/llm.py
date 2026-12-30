"""Camada de IA independente do fornecedor.

Suporta a API da Anthropic e qualquer API compatível com OpenAI (OpenAI, OpenRouter, Groq,
Gemini via endpoint compatível, Ollama local...). Devolve sempre JSON validado pelo chamador.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

import httpx

from ..config import get_settings
from .base import ProviderError, RateLimiter, record_status


@dataclass
class LLMResult:
    data: dict
    model: str
    tokens_in: int = 0
    tokens_out: int = 0


def extract_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ProviderError("IA: resposta sem JSON")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise ProviderError(f"IA: JSON inválido ({e})") from e


DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "anthropic": "claude-haiku-5-5", "openai": "gpt-5-mini", "groq": "openai/gpt-oss-120b"}
DEFAULT_URLS = {"gemini": "https://generativelanguage.googleapis.com/v1beta/openai", "groq": "https://api.groq.com/openai/v1",
                "anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1"}


class LLMClient:
    name = "llm"

    def __init__(self, provider: str | None = None, api_key: str | None = None, model: str | None = None,
                 base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None, status_name: str = "llm"):
        s = get_settings()
        self.status_name = status_name
        self.provider = (provider or s.llm_provider).lower()
        self.api_key = api_key if api_key is not None else s.llm_api_key
        self.model = model or s.llm_model or DEFAULT_MODELS.get(self.provider, "")
        self.base_url = (base_url if base_url is not None else s.llm_base_url) or DEFAULT_URLS.get(self.provider, DEFAULT_URLS["openai"])
        self.timeout = s.llm_timeout_s
        self.transport = transport
        self.limiter = RateLimiter(20, 60)

    @property
    def configured(self) -> bool:
        return bool(self.api_key) or "localhost" in self.base_url or "127.0.0.1" in self.base_url

    @property
    def model_id(self) -> str:
        return f"{self.provider}:{self.model}"

    async def complete_json(self, system: str, user: str, max_tokens: int = 2000) -> LLMResult:
        if not self.configured:
            raise ProviderError("IA: fornecedor não configurado")
        await self.limiter.acquire(max_wait_s=120)
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as c:
                if self.provider == "anthropic":
                    r = await c.post(f"{self.base_url.rstrip('/')}/v1/messages", headers={
                        "x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                        json={"model": self.model, "max_tokens": max_tokens, "temperature": 0.2, "system": system,
                              "messages": [{"role": "user", "content": user}]})
                    r.raise_for_status()
                    d = r.json()
                    text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
                    usage = d.get("usage", {})
                    tin, tout = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
                else:
                    headers = {"content-type": "application/json"}
                    if self.api_key:
                        headers["authorization"] = f"Bearer {self.api_key}"
                    body = {"model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                            "response_format": {"type": "json_object"}}
                    r = await c.post(f"{self.base_url.rstrip('/')}/chat/completions", headers=headers, json=body)
                    if r.status_code == 400 and "response_format" in r.text:
                        body.pop("response_format")
                        r = await c.post(f"{self.base_url.rstrip('/')}/chat/completions", headers=headers, json=body)
                    r.raise_for_status()
                    d = r.json()
                    text = d["choices"][0]["message"]["content"] or ""
                    usage = d.get("usage", {})
                    tin, tout = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        except httpx.HTTPStatusError as e:
            record_status(self.status_name, False, f"HTTP {e.response.status_code}: {e.response.text[:200]}", configured=True)
            raise ProviderError(f"IA: HTTP {e.response.status_code}") from e
        except (httpx.TransportError, KeyError, ValueError) as e:
            record_status(self.status_name, False, str(e), configured=True)
            raise ProviderError(f"IA: {e}") from e
        record_status(self.status_name, True, configured=True)
        return LLMResult(data=extract_json(text), model=self.model_id, tokens_in=tin, tokens_out=tout)


async def _complete_text(self: "LLMClient", system: str, user: str, max_tokens: int = 900) -> str:
    """Resposta em texto livre (usado pelo assistente)."""
    if not self.configured:
        raise ProviderError("IA: fornecedor não configurado")
    await self.limiter.acquire(max_wait_s=60)
    async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as c:
        if self.provider == "anthropic":
            r = await c.post(f"{self.base_url.rstrip('/')}/v1/messages", headers={
                "x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": self.model, "max_tokens": max_tokens, "temperature": 0.3, "system": system,
                      "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        r = await c.post(f"{self.base_url.rstrip('/')}/chat/completions", headers=headers, json={
            "model": self.model, "max_tokens": max_tokens, "temperature": 0.3,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


LLMClient.complete_text = _complete_text



class FallbackLLM:
    """IA principal + IA de reserva: se a principal falhar (limite do dia, erro, sem resposta), tenta a reserva."""
    name = "llm"

    def __init__(self, primary: LLMClient, backup: LLMClient | None):
        self.primary, self.backup = primary, backup
        self.last_used = None

    @property
    def configured(self) -> bool:
        return self.primary.configured or bool(self.backup and self.backup.configured)

    @property
    def model_id(self) -> str:
        return self.primary.model_id if self.primary.configured else (self.backup.model_id if self.backup else self.primary.model_id)

    @property
    def provider(self) -> str:
        return self.primary.provider

    def _order(self) -> list[LLMClient]:
        return [c for c in (self.primary, self.backup) if c is not None and c.configured]

    async def complete_json(self, system: str, user: str, max_tokens: int = 2000) -> LLMResult:
        last: Exception | None = None
        for c in self._order():
            try:
                r = await c.complete_json(system, user, max_tokens)
                self.last_used = c.model_id
                return r
            except ProviderError as e:
                last = e
        raise last or ProviderError("IA: fornecedor não configurado")

    async def complete_text(self, system: str, user: str, max_tokens: int = 900) -> str:
        last: Exception | None = None
        for c in self._order():
            try:
                return await c.complete_text(system, user, max_tokens)
            except (ProviderError, httpx.HTTPError, KeyError) as e:
                last = e
        raise ProviderError(f"IA: {last}" if last else "IA: fornecedor não configurado")


def build() -> FallbackLLM:
    s = get_settings()
    backup = None
    if s.llm_fallback_api_key:
        backup = LLMClient(provider=s.llm_fallback_provider, api_key=s.llm_fallback_api_key, model=s.llm_fallback_model or None,
                           base_url=s.llm_fallback_base_url or "", status_name="llm2")
        backup.model = s.llm_fallback_model or DEFAULT_MODELS.get(backup.provider, backup.model)
    p = LLMClient()
    if backup is None and p.provider == "gemini" and p.api_key and not s.llm_base_url and "lite" not in p.model:
        # a conta grátis do Gemini dá poucas respostas por dia ao modelo maior e centenas ao mais leve: quando o primeiro acaba, segue o segundo com a mesma chave
        backup = LLMClient(provider="gemini", api_key=p.api_key, model="gemini-3.5-flash-lite", base_url="", status_name="llm2")
    return FallbackLLM(p, backup)
