from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from pipeline.core.retry import PermanentStageError, TransientStageError

DEFAULT_TEXT_MODEL = "gemini-4-hydrogen"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def generate_structured_json(
    prompt: str,
    response_schema: dict[str, Any],
    system_instruction: str,
    model: str = DEFAULT_TEXT_MODEL,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Call Gemini REST API with structured JSON output and explicit error classification."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise PermanentStageError(
            "GEMINI_API_KEY is not configured in environment secrets."
        )

    url = f"{GEMINI_API_BASE}/{model}:generateContent"
    payload = {
        "systemInstruction": {
            "parts": [{"text": system_instruction}],
        },
        "contents": [
            {
                "role": "user",
                "parts": [{"text": prompt}],
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
        },
    }

    body_bytes = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url=url,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "User-Agent": "aistudio-build",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw_text = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            err_body = str(exc)

        if exc.code in (400, 401, 403, 404):
            raise PermanentStageError(
                f"Gemini API rejected request (HTTP {exc.code}): {err_body}"
            ) from exc
        if exc.code in (429, 500, 502, 503, 504):
            raise TransientStageError(
                f"Gemini API temporary error (HTTP {exc.code}): {err_body}"
            ) from exc
        raise TransientStageError(
            f"Gemini API HTTP {exc.code}: {err_body}"
        ) from exc
    except urllib.error.URLError as exc:
        raise TransientStageError(f"Network error calling Gemini API: {exc.reason}") from exc
    except TimeoutError as exc:
        raise TransientStageError("Gemini API request timed out.") from exc

    try:
        parsed_resp = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise TransientStageError("Gemini API returned invalid JSON envelope.") from exc

    candidates = parsed_resp.get("candidates") or []
    if not candidates:
        block_reason = parsed_resp.get("promptFeedback", {}).get("blockReason")
        raise PermanentStageError(
            f"Gemini API returned no candidates (blockReason={block_reason})."
        )

    parts = candidates[0].get("content", {}).get("parts") or []
    text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
    combined = "".join(text_chunks).strip()
    if not combined:
        raise TransientStageError("Gemini API returned empty text content.")

    try:
        result = json.loads(combined)
    except json.JSONDecodeError as exc:
        raise TransientStageError(
            f"Gemini JSON schema output could not be parsed: {exc}"
        ) from exc

    if not isinstance(result, dict):
        raise TransientStageError("Expected top-level JSON object from Gemini.")

    return result
