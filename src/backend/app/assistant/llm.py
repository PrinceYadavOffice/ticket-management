"""LLM access. One small interface so the agent never talks to Gemini directly.

Why an interface: tests plug in a scripted fake (no API calls, no quota), and
swapping provider later means changing only this file.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import settings


class LLMError(Exception):
    """The LLM could not be reached or returned nothing usable."""


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None  # provider-native message, replayed as-is on the next call


# Message shapes passed to generate():
#   {"role": "user", "text": "..."}
#   {"role": "assistant", "text": "..."}
#   {"role": "assistant_tool_calls", "response": LLMResponse}
#   {"role": "tool_results", "results": [{"name": "...", "result": {...}}]}
Message = dict[str, Any]


class LLMClient(Protocol):
    def generate(self, system: str, messages: list[Message], tools: list[dict]) -> LLMResponse: ...

    def embed(self, texts: list[str], kind: str) -> list[list[float]]: ...


class GeminiLLM:
    """Gemini via Google AI Studio key (google-genai SDK)."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        embedding_model: str | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else settings.gemini_api_key
        self.model = model or settings.gemini_model
        self.embedding_model = embedding_model or settings.gemini_embedding_model
        self._client = None

    def _get_client(self):
        if not self.api_key:
            raise LLMError("GEMINI_API_KEY is not set. Add it to the .env file.")
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _with_retry(self, fn):
        """Retry rate-limit / server errors twice; anything else fails fast."""
        from google.genai import errors

        last: Exception | None = None
        for attempt in range(3):
            try:
                return fn()
            except errors.APIError as exc:
                last = exc
                if getattr(exc, "code", None) not in (429, 500, 502, 503, 504):
                    break
                time.sleep(1.5 * (attempt + 1))
            except Exception as exc:  # network errors, timeouts
                last = exc
                break
        raise LLMError(f"Gemini request failed: {last}") from last

    def generate(self, system: str, messages: list[Message], tools: list[dict]) -> LLMResponse:
        from google.genai import types

        client = self._get_client()
        contents = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                contents.append(types.Content(role="user", parts=[types.Part(text=msg["text"])]))
            elif role == "assistant":
                contents.append(types.Content(role="model", parts=[types.Part(text=msg["text"])]))
            elif role == "assistant_tool_calls":
                # Replay Gemini's own message untouched (keeps its thought signatures).
                contents.append(msg["response"].raw)
            elif role == "tool_results":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(name=r["name"], response=r["result"])
                            for r in msg["results"]
                        ],
                    )
                )

        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0.2,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t["name"],
                            description=t["description"],
                            parameters_json_schema=t["parameters"],
                        )
                        for t in tools
                    ]
                )
            ]
            if tools
            else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        response = self._with_retry(
            lambda: client.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        )
        if not response.candidates or response.candidates[0].content is None:
            raise LLMError("Gemini returned an empty response")

        calls = [
            ToolCall(name=fc.name, args=dict(fc.args or {}))
            for fc in (response.function_calls or [])
        ]
        text = ""
        if not calls:
            try:
                text = response.text or ""
            except Exception:
                text = ""
        return LLMResponse(text=text, tool_calls=calls, raw=response.candidates[0].content)

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        """kind is "document" (when ingesting) or "query" (when searching)."""
        from google.genai import types

        client = self._get_client()
        task = "RETRIEVAL_DOCUMENT" if kind == "document" else "RETRIEVAL_QUERY"
        response = self._with_retry(
            lambda: client.models.embed_content(
                model=self.embedding_model,
                contents=texts,
                config=types.EmbedContentConfig(task_type=task, output_dimensionality=768),
            )
        )
        return [list(e.values) for e in response.embeddings]
