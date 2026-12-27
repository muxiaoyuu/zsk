# Connects to local Ollama chat and embedding processes and the CPU reranker.

import asyncio
import json
from dataclasses import dataclass
from math import isfinite
from typing import Literal

import httpx
from pydantic import BaseModel, Field, HttpUrl, SecretStr, ValidationError

from .errors import DependencyError
from .settings import Settings

ModelPurpose = Literal["chat", "embed", "rerank"]
ModelProtocol = Literal["ollama", "openai"]


@dataclass(frozen=True, slots=True)
class ModelTarget:
    base_url: HttpUrl
    model: str
    key: SecretStr | None = None
    protocol: ModelProtocol = "ollama"


def default_target(settings: Settings, purpose: ModelPurpose) -> ModelTarget:
    """Resolve the configured local endpoint for a model purpose."""
    if purpose == "chat":
        return ModelTarget(settings.ollama_url, settings.chat_model)
    if purpose == "embed":
        return ModelTarget(settings.embed_url, settings.embed_model)
    return ModelTarget(settings.rerank_url, settings.rerank_model)


class Claim(BaseModel):
    claim: str = Field(min_length=1, max_length=1000)
    evidence_id: str = Field(min_length=1, max_length=36)
    short_quote: str = Field(min_length=1, max_length=1000)


class ChatOutput(BaseModel):
    claims: list[Claim] = Field(max_length=12)


class MeasuredClaims(list[Claim]):
    """Carry provider-reported counters alongside the existing claims list."""

    def __init__(self, claims: list[Claim], response: dict, *, protocol: ModelProtocol = "ollama"):
        super().__init__(claims)
        if protocol == "openai":
            usage = response.get("usage")
            counters = usage if isinstance(usage, dict) else {}
            self.token_in = self.counter(counters.get("prompt_tokens"))
            self.token_out = self.counter(counters.get("completion_tokens"))
        else:
            self.token_in = self.counter(response.get("prompt_eval_count"))
            self.token_out = self.counter(response.get("eval_count"))

    @staticmethod
    def counter(value: object) -> int | None:
        """Keep missing, boolean and invalid counters unknown."""
        return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


class ModelRuntime:
    """Run local inference with independent CPU and GPU concurrency limits."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = httpx.AsyncClient(trust_env=False, follow_redirects=False)
        self.chat_slot = asyncio.Semaphore(1)
        self.embed_slot = asyncio.Semaphore(1)
        self.rerank_slot = asyncio.Semaphore(1)

    async def close(self) -> None:
        """Close pooled connections to the local inference processes."""
        await self.client.aclose()

    async def _post(
        self, target: ModelTarget, path: str, data: dict, timeout: float, error: str, *, probe: bool,
    ) -> dict:
        """Call one local inference endpoint without exposing backend error bodies."""
        try:
            headers = {"Authorization": f"Bearer {target.key.get_secret_value()}"} if target.key else None
            url = str(target.base_url).rstrip("/") + path
            response = await self.client.post(url, json=data, timeout=timeout, headers=headers)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("unexpected response shape")
            return result
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if probe:
                if status in (401, 403):
                    error = "model_probe_auth_failed"
                elif status == 404:
                    error = "model_probe_not_found"
                elif status in (400, 405, 415, 422):
                    error = "model_probe_unsupported"
                elif 300 <= status < 400:
                    error = "model_probe_redirect"
            raise DependencyError(error) from None
        except httpx.TimeoutException:
            raise DependencyError("model_probe_timeout" if probe else error) from None
        except ValueError:
            raise DependencyError("chat_response_invalid" if target.protocol == "openai" else error) from None
        except httpx.HTTPError:
            raise DependencyError(error) from None

    async def embed(self, inputs: list[str], *, probe_target: ModelTarget | None = None) -> list[list[float]]:
        """Request untruncated BGE-M3 CPU embeddings and verify the vector dimensions."""
        settings = self.settings
        target = probe_target or default_target(settings, "embed")
        async with self.embed_slot:
            result = await self._post(
                target, "/api/embed",
                {
                    "model": target.model, "input": inputs, "truncate": False,
                    "keep_alive": "0" if probe_target else settings.embed_keep_alive, "options": {"num_gpu": 0},
                },
                settings.embed_timeout, "embedding_unavailable", probe=probe_target is not None,
            )
        vectors = result.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(inputs):
            raise DependencyError("embedding_response_invalid")
        for vector in vectors:
            if (
                not isinstance(vector, list) or len(vector) != settings.embed_dimensions
                or not all(type(value) in (int, float) and isfinite(value) for value in vector)
                or not any(vector)
            ):
                raise DependencyError("embedding_response_invalid")
        return vectors

    async def rerank(
        self, question: str, documents: list[str], *, probe_target: ModelTarget | None = None,
    ) -> dict[int, float]:
        """Get and validate one score per candidate from the local CPU Cross-Encoder."""
        settings = self.settings
        target = probe_target or default_target(settings, "rerank")
        async with self.rerank_slot:
            payload = await self._post(
                target, "/v1/rerank",
                {"model": target.model, "query": question, "documents": documents, "top_n": len(documents)},
                settings.model_timeout, "reranker_unavailable", probe=probe_target is not None,
            )
        scores: dict[int, float] = {}
        try:
            for item in payload["results"]:
                index, score = item["index"], item["relevance_score"]
                if type(index) is not int or type(score) not in (int, float) or not isfinite(score) or index in scores:
                    raise ValueError("invalid score")
                scores[index] = float(score)
            if set(scores) != set(range(len(documents))):
                raise ValueError("missing score")
        except (KeyError, TypeError, ValueError) as exc:
            raise DependencyError("reranker_response_invalid") from exc
        return scores

    async def chat(
        self, messages: list[dict[str, str]], *, probe_target: ModelTarget | None = None,
        target: ModelTarget | None = None,
    ) -> list[Claim]:
        """Generate structured claims on the chosen chat backend using the existing request slot."""
        settings = self.settings
        target = probe_target or target or default_target(settings, "chat")
        try:
            await asyncio.wait_for(self.chat_slot.acquire(), timeout=settings.chat_queue_seconds)
        except TimeoutError as exc:
            raise DependencyError("model_queue_timeout") from exc
        try:
            if target.protocol == "openai":
                return await self.openai_chat(messages, target, probe=probe_target is not None)
            result = await self._post(
                target, "/api/chat",
                {
                    "model": target.model, "messages": messages, "stream": False, "think": False,
                    "format": ChatOutput.model_json_schema(), "keep_alive": "0" if probe_target else settings.chat_keep_alive,
                    "options": {
                        "num_ctx": settings.chat_context, "num_predict": 32 if probe_target else settings.chat_output,
                        "temperature": settings.chat_temperature,
                    },
                },
                settings.model_timeout, "chat_model_unavailable", probe=probe_target is not None,
            )
        finally:
            self.chat_slot.release()
        try:
            return MeasuredClaims(ChatOutput.model_validate(json.loads(result["message"]["content"])).claims, result)
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            raise DependencyError("chat_response_invalid") from exc

    async def openai_chat(
        self, messages: list[dict[str, str]], target: ModelTarget, *, probe: bool,
    ) -> MeasuredClaims:
        """Append /chat/completions to the approved base, retaining any explicit /v1 prefix."""
        schema = json.dumps(ChatOutput.model_json_schema(), ensure_ascii=False)
        instruction = {
            "role": "system",
            "content": f'只返回一个 json 对象，符合以下 json schema：{schema}。无依据时返回 {{"claims":[]}}。',
        }
        body = {
            "model": target.model, "messages": [instruction, *messages], "stream": False,
            "temperature": self.settings.chat_temperature, "max_tokens": self.settings.chat_output,
            "response_format": {"type": "json_object"},
        }
        if target.base_url.host == "api.deepseek.com":
            # Keep the bounded output budget for citation JSON on the official DeepSeek endpoint.
            body["thinking"] = {"type": "disabled"}
        response = await self._post(
            target, "/chat/completions", body,
            self.settings.model_timeout, "chat_model_unavailable", probe=probe,
        )
        try:
            choice = response["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") == "length" or not isinstance(content, str) or not content.strip():
                raise ValueError("incomplete response")
            return MeasuredClaims(ChatOutput.model_validate(json.loads(content)).claims, response, protocol="openai")
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise DependencyError("chat_response_invalid") from None

    async def probe(self, purpose: ModelPurpose, target: ModelTarget) -> None:
        """Verify service capability with synthetic input and the existing response validators."""
        try:
            async with asyncio.timeout(self.settings.model_probe_timeout):
                match purpose:
                    case "chat":
                        await self.chat([{"role": "user", "content": 'Return {"claims":[]}.'}], probe_target=target)
                    case "embed":
                        await self.embed(["设备巡检记录"], probe_target=target)
                    case "rerank":
                        await self.rerank("设备巡检", ["记录设备巡检结果。", "食堂菜单。"], probe_target=target)
        except TimeoutError:
            raise DependencyError("model_probe_timeout") from None
