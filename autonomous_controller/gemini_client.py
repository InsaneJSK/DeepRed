"""Gemini REST adapter with bounded, paced requests and no provider fallback."""

import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_MODEL = "gemini-3.5-flash-lite"


def response_schema(value):
    """Translate our disjoint action union to Gemini's JSON Schema subset."""
    if isinstance(value, list):
        return [response_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key == "const":
            result.update(type="string", enum=[item])
        else:
            result["anyOf" if key == "oneOf" else key] = response_schema(item)
    return result


class GeminiClient:
    def __init__(self, model=DEFAULT_MODEL, *, api_key=None, timeout=180, interval=5):
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", model):
            raise ValueError("Use a Gemini model ID, without a URL or models/ prefix")
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        if not self._api_key.strip():
            raise ValueError("Set GEMINI_API_KEY in your environment before selecting Gemini")
        if interval < 0 or timeout <= 0:
            raise ValueError("Request interval must be nonnegative and timeout positive")
        self.model, self.timeout, self.interval = model, timeout, interval
        self._next_request = 0.0

    def request(self, messages, schema):
        system = []
        contents = []
        for message in messages:
            role = message["role"]
            if role == "system":
                system.append({"text": message["content"]})
            elif role in ("user", "assistant"):
                contents.append(
                    {
                        "role": "model" if role == "assistant" else "user",
                        "parts": [{"text": message["content"]}],
                    }
                )
            else:
                raise ValueError("Unsupported Gemini message role")
        payload = {
            "contents": contents,
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 2048,
                "responseMimeType": "application/json",
                "responseJsonSchema": response_schema(schema),
            },
        }
        if system:
            payload["systemInstruction"] = {"parts": system}
        request = Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
            json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": self._api_key},
        )
        remaining = self._next_request - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        self._next_request = time.monotonic() + self.interval
        # One attempt per counted call. Never retry or switch model on quota errors.
        try:
            with urlopen(request, timeout=self.timeout) as response:
                data = json.load(response)
        except HTTPError as error:
            error.close()
            hint = (
                "Quota/rate limit reached; retry later."
                if error.code == 429
                else ("Check API access, model ID and request configuration.")
            )
            # Provider bodies and transport exception strings can contain secrets.
            raise OSError(f"Gemini HTTP {error.code}. {hint}") from None
        except (URLError, TimeoutError):
            raise OSError("Gemini connection failed or timed out") from None
        candidates = data.get("candidates", [])
        if not candidates or candidates[0].get("finishReason") != "STOP":
            raise ValueError("Gemini returned no complete action (blocked or truncated response)")
        text = "".join(
            part.get("text", "")
            for part in candidates[0].get("content", {}).get("parts", [])
            if not part.get("thought")
        )
        if not text.strip():
            raise ValueError("Gemini returned no action text")
        normalized = {
            "message": {"content": text},
            "provider": "gemini",
            "model": data.get("modelVersion", self.model),
        }
        usage = data.get("usageMetadata", {})
        counts = [usage.get("promptTokenCount"), usage.get("candidatesTokenCount")]
        thoughts = usage.get("thoughtsTokenCount", 0)
        if all(type(n) is int and n >= 0 for n in [*counts, thoughts]):
            normalized.update(
                prompt_eval_count=counts[0],
                eval_count=counts[1] + thoughts,
                thinking_tokens=thoughts,
            )
        return normalized
