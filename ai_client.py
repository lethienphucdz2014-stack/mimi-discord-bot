from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from config import Settings

logger = logging.getLogger("waguri-bot.ai")

COMPLEX_KEYWORDS = (
    "giải thích",
    "phân tích",
    "so sánh",
    "tại sao",
    "vì sao",
    "làm sao để",
    "hướng dẫn",
    "viết thơ",
    "làm thơ",
    "kể chuyện",
    "tư vấn",
    "lời khuyên",
    "tóm tắt",
    "bài tập",
    "lập trình",
    "code",
    "toán",
    "dịch",
    "tâm sự",
)


def is_complex_prompt(text: str) -> bool:
    """Return True when a message needs the deeper, slower model."""
    normalized = text.strip().lower()
    if len(normalized) >= 140 or len(normalized.split()) >= 28:
        return True
    return any(keyword in normalized for keyword in COMPLEX_KEYWORDS)


class AIClientError(Exception):
    """User-friendly error raised when the AI provider fails."""


class AIClient:
    """Async AI client with smart fast/deep routing, Gemini, Ollama, and OpenAI-compatible support."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(120.0))
        self.last_provider_used: str | None = None
        self.last_model_used: str | None = None

    async def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            await self._client.aclose()

    def _provider_chain(self) -> list[str]:
        """Return ordered providers to try for the current configuration."""
        if self.settings.ai_provider != "auto":
            return [self.settings.ai_provider]

        chain: list[str] = []
        if self.settings.gemini_api_key.startswith("AIza"):
            chain.append("gemini")
        if self.settings.openai_api_key:
            chain.append("openai_compatible")
        chain.append("ollama")
        return chain

    def select_ollama_model(self, messages: list[dict[str, str]]) -> str:
        """Use the fast local model for casual chat and the deep model for hard prompts."""
        if not self.settings.ollama_fast_model:
            return self.settings.ollama_model
        latest_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if is_complex_prompt(latest_user):
            return self.settings.ollama_model
        return self.settings.ollama_fast_model

    def active_model_label(self) -> str:
        """Return a human-readable provider/model identifier."""
        ollama_label = (
            f"Ollama Local (nhanh: {self.settings.ollama_fast_model} | khó: {self.settings.ollama_model})"
            if self.settings.ollama_fast_model
            else f"Ollama Local ({self.settings.ollama_model})"
        )
        mapping = {
            "gemini": f"Gemini ({self.settings.gemini_model})",
            "ollama": ollama_label,
            "openai_compatible": f"Cloud/OpenAI-Compatible ({self.settings.openai_model})",
        }
        if self.settings.ai_provider == "auto":
            chain_labels = " → ".join(mapping[p] for p in self._provider_chain())
            return f"Auto ({chain_labels})"
        return mapping.get(self.settings.ai_provider, self.settings.ai_provider)

    async def check_ollama_online(self) -> tuple[bool, list[str]]:
        """Ping local Ollama quickly to verify whether it is online and list loaded models."""
        try:
            resp = await self._client.get(
                f"{self.settings.ollama_base_url}/api/tags",
                timeout=2.5,
            )
            if resp.status_code != 200:
                return False, []
            data = resp.json()
            models = [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
            return True, models
        except httpx.HTTPError:
            return False, []

    async def generate_reply(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
    ) -> str:
        """Generate a reply from the configured AI backend(s)."""
        handlers = {
            "gemini": self._call_gemini,
            "ollama": self._call_ollama,
            "openai_compatible": self._call_openai_compatible,
        }
        providers = self._provider_chain()
        errors: list[str] = []

        for provider in providers:
            handler = handlers.get(provider)
            if handler is None:
                continue
            try:
                reply, model_used = await self._call_with_retry(
                    provider, handler, system_prompt, messages
                )
                cleaned = _strip_wrapping_quotes(reply.strip())
                if not cleaned:
                    raise AIClientError("AI trả về phản hồi trống.")
                self.last_provider_used = provider
                self.last_model_used = model_used
                return cleaned
            except AIClientError as exc:
                errors.append(f"{provider}: {exc}")
                if len(providers) > 1:
                    logger.warning("Provider '%s' lỗi, tự chuyển sang dự phòng: %s", provider, exc)
                    continue
                raise

        raise AIClientError(" | ".join(errors) if errors else "Không có AI provider khả dụng.")

    async def _call_with_retry(
        self,
        provider: str,
        handler: Any,
        system_prompt: str,
        messages: list[dict[str, str]],
    ) -> tuple[str, str]:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                return await handler(system_prompt, messages)
            except httpx.ConnectError as exc:
                last_error = exc
                if provider == "ollama":
                    raise AIClientError(
                        f"Không kết nối được tới Ollama tại {self.settings.ollama_base_url}. "
                        "Hãy chắc chắn bạn đã mở ứng dụng Ollama trên máy nhé!"
                    ) from exc
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
            except AIClientError:
                raise
            except Exception as exc:
                raise AIClientError(f"Lỗi gọi AI: {exc}") from exc

        raise AIClientError(f"Không thể nhận phản hồi từ AI sau khi thử lại: {last_error}")

    async def _post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        response = await self._client.post(url, json=payload, headers=headers or {})
        if response.status_code in (401, 403):
            raise AIClientError(
                "API key không hợp lệ hoặc chưa có quyền truy cập. Kiểm tra lại file .env nhé!"
            )
        if response.status_code == 404:
            raise AIClientError(
                f"Không tìm thấy model hoặc endpoint ({url}). Hãy kiểm tra tên model trong .env!"
            )
        if response.status_code == 429:
            raise AIClientError("Nhà cung cấp API đang giới hạn tốc độ tạm thời (429).")
        if response.status_code >= 400:
            detail = response.text[:300]
            raise AIClientError(f"Lỗi từ API ({response.status_code}): {detail}")
        return response.json()

    async def _call_gemini(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
    ) -> tuple[str, str]:
        if not self.settings.gemini_api_key:
            raise AIClientError("Thiếu GEMINI_API_KEY trong file .env.")

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent"
        )
        contents = [
            {
                "role": "model" if msg["role"] == "assistant" else "user",
                "parts": [{"text": msg["content"]}],
            }
            for msg in messages
        ]
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {
                "temperature": self.settings.temperature,
                "maxOutputTokens": self.settings.max_output_tokens,
            },
        }
        data = await self._post_json(
            url,
            payload,
            headers={"x-goog-api-key": self.settings.gemini_api_key},
        )
        candidates = data.get("candidates") or []
        if not candidates:
            raise AIClientError("Gemini không trả về câu trả lời (có thể bị bộ lọc chặn).")
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in parts), self.settings.gemini_model

    async def _call_ollama(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
    ) -> tuple[str, str]:
        model = self.select_ollama_model(messages)
        url = f"{self.settings.ollama_base_url}/api/chat"
        payload = {
            "model": model,
            "stream": False,
            "keep_alive": "15m",
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            "options": {
                "temperature": self.settings.temperature,
                "num_predict": self.settings.max_output_tokens,
                "num_ctx": self.settings.ollama_num_ctx,
            },
        }
        data = await self._post_json(url, payload)
        return str(data.get("message", {}).get("content", "")), model

    async def _call_openai_compatible(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
    ) -> tuple[str, str]:
        url = f"{self.settings.openai_base_url}/chat/completions"
        headers: dict[str, str] = {}
        if self.settings.openai_api_key:
            headers["Authorization"] = f"Bearer {self.settings.openai_api_key}"

        payload = {
            "model": self.settings.openai_model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_output_tokens,
        }
        data = await self._post_json(url, payload, headers=headers)
        choices = data.get("choices") or []
        if not choices:
            raise AIClientError("Endpoint OpenAI-compatible không trả về lựa chọn nào.")
        return str(choices[0].get("message", {}).get("content", "")), self.settings.openai_model


def _strip_wrapping_quotes(text: str) -> str:
    if len(text) >= 2 and (
        (text.startswith("“") and text.endswith("”"))
        or (text.startswith('"') and text.endswith('"'))
    ):
        return text[1:-1].strip()
    return text
