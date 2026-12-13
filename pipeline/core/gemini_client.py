from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any

from pipeline.core.retry import PermanentStageError, TransientStageError

logger = logging.getLogger("gemini_client")

DEFAULT_TEXT_MODEL = "gemini-2.5-flash"
FALLBACK_TEXT_MODELS = ["gemini-2.5-flash-lite", "gemini-2.0-flash"]
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def get_configured_gemini_keys() -> list[str]:
    """Retrieve all non-empty configured Gemini API keys in order of precedence."""
    keys: list[str] = []
    for var in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"):
        val = os.environ.get(var, "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys


def generate_structured_json(
    prompt: str,
    response_schema: dict[str, Any],
    system_instruction: str,
    model: str = DEFAULT_TEXT_MODEL,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Call Gemini REST API with structured JSON output, multi-key rotation, model fallback, and retry backoff."""
    keys = get_configured_gemini_keys()
    if not keys:
        raise PermanentStageError(
            "No Gemini API key configured in environment secrets (checked GEMINI_API_KEY, GEMINI_API_KEY_2, GEMINI_API_KEY_3)."
        )

    # Build ordered model candidates list without duplicates
    models_to_try: list[str] = [model]
    for m in FALLBACK_TEXT_MODELS:
        if m not in models_to_try:
            models_to_try.append(m)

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

    last_error: Exception | None = None
    attempt = 0
    max_total_attempts = max(6, len(models_to_try) * len(keys) * 2)

    model_idx = 0
    key_idx = 0

    while attempt < max_total_attempts:
        current_model = models_to_try[model_idx]
        current_key = keys[key_idx]
        key_label = f"key_{key_idx + 1}/{len(keys)}"
        url = f"{GEMINI_API_BASE}/{current_model}:generateContent"

        request = urllib.request.Request(
            url=url,
            data=body_bytes,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": current_key,
                "User-Agent": "aistudio-build",
            },
        )

        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                raw_text = response.read().decode("utf-8")

            parsed_resp = json.loads(raw_text)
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

            result = json.loads(combined)
            if not isinstance(result, dict):
                raise TransientStageError("Expected top-level JSON object from Gemini.")

            return result

        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:600]
            except Exception:
                err_body = str(exc)

            is_rate_limit = exc.code == 429
            is_high_demand = (
                exc.code == 503
                or "high demand" in err_body.lower()
                or "overloaded" in err_body.lower()
                or "resource_exhausted" in err_body.lower()
            )
            is_auth_error = exc.code in (401, 403) and (
                "key" in err_body.lower() or "permission" in err_body.lower() or "credential" in err_body.lower()
            )
            is_model_error = exc.code == 404 or (
                exc.code == 400 and ("model" in err_body.lower() or "not found" in err_body.lower())
            )

            attempt += 1
            last_error = exc
            delay = min(30.0, 4.0 * (1.6 ** min(attempt, 6)))

            if is_rate_limit or is_high_demand:
                status_desc = "HTTP 429 (Rate Limit)" if is_rate_limit else f"HTTP {exc.code} (High Demand)"
                if len(keys) > 1 and (key_idx + 1) < len(keys):
                    key_idx += 1
                    print(
                        f"[GeminiClient] {status_desc} on model '{current_model}' with {key_label}. "
                        f"Rotating to key {key_idx + 1}/{len(keys)}..."
                    )
                    time.sleep(min(delay, 5.0))
                    continue

                key_idx = 0
                if (model_idx + 1) < len(models_to_try):
                    next_model = models_to_try[model_idx + 1]
                    model_idx += 1
                    print(
                        f"[GeminiClient] {status_desc} on model '{current_model}'. "
                        f"Falling back to secondary model '{next_model}' (retry delay: {delay:.1f}s)..."
                    )
                    time.sleep(delay)
                    continue

                model_idx = 0
                print(
                    f"[GeminiClient] {status_desc} across all keys & models. "
                    f"Backing off for {delay:.1f}s (attempt {attempt}/{max_total_attempts})..."
                )
                time.sleep(delay)
                continue

            elif is_auth_error and len(keys) > 1 and (key_idx + 1) < len(keys):
                key_idx += 1
                print(
                    f"[GeminiClient] Auth error (HTTP {exc.code}) with {key_label}. "
                    f"Rotating to key {key_idx + 1}/{len(keys)}..."
                )
                time.sleep(2.0)
                continue

            elif is_model_error and (model_idx + 1) < len(models_to_try):
                next_model = models_to_try[model_idx + 1]
                model_idx += 1
                print(
                    f"[GeminiClient] Model '{current_model}' unavailable (HTTP {exc.code}). "
                    f"Switching to '{next_model}'..."
                )
                time.sleep(2.0)
                continue

            elif exc.code in (400, 401, 403, 404):
                raise PermanentStageError(
                    f"Gemini API rejected request (HTTP {exc.code}) on model '{current_model}': {err_body}"
                ) from exc

            elif exc.code in (500, 502, 504):
                print(
                    f"[GeminiClient] Transient HTTP {exc.code} on '{current_model}'. "
                    f"Retrying in {delay:.1f}s..."
                )
                time.sleep(delay)
                continue

            else:
                time.sleep(delay)
                continue

        except (urllib.error.URLError, TimeoutError) as exc:
            attempt += 1
            last_error = exc
            delay = min(30.0, 4.0 * (1.5 ** min(attempt, 6)))
            print(f"[GeminiClient] Network/Timeout error on '{current_model}': {exc}. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            if len(keys) > 1:
                key_idx = (key_idx + 1) % len(keys)
            elif (model_idx + 1) < len(models_to_try):
                model_idx += 1
            continue

        except (json.JSONDecodeError, TransientStageError) as exc:
            attempt += 1
            last_error = exc
            delay = min(30.0, 3.0 * (1.5 ** min(attempt, 5)))
            print(f"[GeminiClient] Envelope/parse error on '{current_model}': {exc}. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            continue

    raise TransientStageError(
        f"Gemini API exhausted {attempt} attempts across models {models_to_try} and {len(keys)} keys. Last error: {last_error}"
    ) from last_error
