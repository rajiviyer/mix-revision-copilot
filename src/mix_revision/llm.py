"""Replaceable model adapter and stateless OpenAI Responses implementation."""

from __future__ import annotations

import json
from urllib import error as urlerror
from urllib import request


class ProviderError(RuntimeError):
    def __init__(self, code, message, remedy):
        self.code, self.remedy = code, remedy
        super().__init__(message)


class OpenAIResponsesAdapter:
    """Send all supplied input items on every call; API key stays in memory."""

    provider = "openai"

    def __init__(self, *, api_key, model, timeout=60):
        if not isinstance(api_key, str) or not api_key or not isinstance(model, str) or not model:
            raise ValueError("Supply an API key and a model name.")
        self._api_key = api_key
        self.model = model
        self.timeout = timeout

    def complete(self, history, tools):
        payload = json.dumps({"model": self.model, "store": False, "input": history,
                              "tools": tools, "parallel_tool_calls": False},
                             ensure_ascii=True, allow_nan=False).encode("utf-8")
        req = request.Request("https://api.openai.com/v1/responses", data=payload, method="POST",
                              headers={"Authorization": "Bearer " + self._api_key, "Content-Type": "application/json"})
        try:
            with request.urlopen(req, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urlerror.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                code = detail.get("error", {}).get("code")
            except (ValueError, UnicodeError, AttributeError):
                code = None
            if code in ("context_length_exceeded", "max_tokens_exceeded"):
                raise ProviderError("HISTORY_LIMIT", "The full interaction exceeds the provider's context limit.",
                                    "Start a new conversation; no history was removed.") from exc
            raise ProviderError("PROVIDER_ERROR", f"The model provider returned HTTP {exc.code}.",
                                "Check credentials, model access and connectivity, then retry.") from exc
        except (urlerror.URLError, TimeoutError, OSError, ValueError, UnicodeError) as exc:
            raise ProviderError("PROVIDER_ERROR", "The model provider could not complete the request.",
                                "Check connectivity and retry.") from exc
        if not isinstance(result, dict) or result.get("status") != "completed" or not isinstance(result.get("output"), list):
            raise ProviderError("PROVIDER_INCOMPLETE", "The model response was incomplete.",
                                "Retry the request or choose a model with sufficient capacity.")
        return result["output"]
