"""Gemini Interactions API client and protocol for testable LLM calls."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Protocol

import httpx

from app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)

JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LLMClientProtocol(Protocol):
    """Minimal async LLM interface used by the agentic workflow and memory."""

    async def complete(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.2,
    ) -> str: ...

    async def complete_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


def extract_interaction_text(payload: dict[str, Any]) -> str:
    """Extract assistant text from a Gemini Interactions API response."""
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    outputs = payload.get("outputs")
    if isinstance(outputs, list):
        parts = [
            str(item.get("text", "")).strip()
            for item in outputs
            if isinstance(item, dict)
            and item.get("type") == "text"
            and item.get("text")
        ]
        if parts:
            return "\n".join(parts)

    steps = payload.get("steps")
    if isinstance(steps, list):
        step_parts: list[str] = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("type") != "model_output":
                continue
            content = step.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("text"):
                        step_parts.append(str(block["text"]).strip())
        if step_parts:
            return "\n".join(step_parts)

    raise ServiceUnavailableError(detail="LLM returned an unexpected empty response.")


class GeminiInteractionsClient:
    """Async REST client for Gemini /v1beta/interactions."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-4-hydrogen",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_seconds: float = 30.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    async def complete(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.2,
    ) -> str:
        """Send a stateless interaction request to Gemini."""
        if not self._api_key or self._api_key == "YOUR_KEY_HERE":
            raise ServiceUnavailableError(
                detail="LLM service is not configured (missing GEMINI_API_KEY)."
            )

        url = f"{self._base_url}/interactions"
        body: dict[str, Any] = {
            "model": self._model,
            "input": prompt,
            "system_instruction": system_instruction,
            "store": False,
            "generation_config": {"temperature": temperature},
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }

        try:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            logger.warning("Gemini API request timed out")
            raise ServiceUnavailableError(
                detail="The AI model timed out. Please try again."
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("Gemini API network error: %s", exc)
            raise ServiceUnavailableError(
                detail="The AI model is temporarily unreachable."
            ) from exc

        if response.status_code >= 400:
            logger.warning(
                "Gemini API error status=%s body=%s",
                response.status_code,
                response.text[:300],
            )
            raise ServiceUnavailableError(
                detail="The AI model failed to process your request."
            )

        data: Any = response.json()
        if not isinstance(data, dict):
            raise ServiceUnavailableError(detail="LLM returned a non-object response.")
        return extract_interaction_text(data)

    async def complete_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        """Request a strict JSON object from the LLM and parse it safely."""
        raw = await self.complete(
            system_instruction=system_instruction,
            prompt=prompt,
            temperature=temperature,
        )
        cleaned = JSON_FENCE_RE.sub("", raw).strip()
        try:
            parsed: Any = json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                try:
                    parsed = json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    return {}
            else:
                return {}
        return parsed if isinstance(parsed, dict) else {}
