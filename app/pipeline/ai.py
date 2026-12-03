"""The one place that talks to the Anthropic API.

Every call uses structured output (a Pydantic model), checks `stop_reason`
before trusting `parsed_output`, and returns usage, request id and cost so the
run view can show exactly what the model was asked and what it cost.
"""
from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .. import config

_client = None
_lock = threading.Lock()
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def available() -> bool:
    return config.reader_mode() == "claude"


def client():
    global _client
    with _lock:
        if _client is None:
            import anthropic

            _client = anthropic.Anthropic(max_retries=2, timeout=180.0)
        return _client


@dataclass
class AIResult:
    ok: bool
    parsed: Any = None
    error: str = ""
    meta: dict = field(default_factory=dict)


def pdf_block(pdf_bytes: bytes) -> dict:
    return {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(pdf_bytes).decode("ascii")},
    }


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return round(input_tokens / 1e6 * config.PRICE_IN_PER_M + output_tokens / 1e6 * config.PRICE_OUT_PER_M, 6)


def parse(output_format, content: list[dict], *, effort: str, max_tokens: int = 16000, system: str | None = None,
          purpose: str = "") -> AIResult:
    """Structured call. Never raises: failures come back as AIResult(ok=False)."""
    import anthropic

    t0 = time.perf_counter()
    kwargs: dict[str, Any] = dict(
        model=config.MODEL,
        max_tokens=max_tokens,
        output_config={"effort": effort},
        output_format=output_format,
        messages=[{"role": "user", "content": content}],
    )
    if system:
        kwargs["system"] = system
    use_fallbacks = config.USE_FALLBACKS
    resp = None
    err = ""
    for attempt in range(2):
        call = dict(kwargs)
        if use_fallbacks:
            call["betas"] = [FALLBACK_BETA]
            call["fallbacks"] = "default"
        try:
            resp = client().beta.messages.parse(**call)
            break
        except anthropic.BadRequestError as e:
            # If the account cannot use server-side fallbacks, retry once without them.
            if use_fallbacks and "fallback" in str(e).lower() and attempt == 0:
                use_fallbacks = False
                continue
            err = f"Bad request: {getattr(e, 'message', e)}"
        except anthropic.AuthenticationError:
            err = "Authentication failed: check ANTHROPIC_API_KEY"
        except anthropic.PermissionDeniedError as e:
            err = f"Permission denied: {getattr(e, 'message', e)}"
        except anthropic.NotFoundError:
            err = f"Model or endpoint not found ({config.MODEL})"
        except anthropic.RateLimitError:
            err = "Rate limited by the API; try again shortly"
        except anthropic.APIStatusError as e:
            err = f"API error {e.status_code}: {getattr(e, 'message', e)}"
        except anthropic.APIConnectionError:
            err = "Could not reach the Anthropic API"
        except Exception as e:  # validation of the parsed output, etc.
            err = f"{type(e).__name__}: {e}"
        break

    ms = round((time.perf_counter() - t0) * 1000, 1)
    meta: dict[str, Any] = {"model": config.MODEL, "effort": effort, "purpose": purpose, "duration_ms": ms,
                            "fallbacks": use_fallbacks}
    if resp is None:
        return AIResult(ok=False, error=err or "No response", meta=meta)

    usage = getattr(resp, "usage", None)
    in_tok = int(getattr(usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(usage, "output_tokens", 0) or 0)
    meta.update({
        "served_by": getattr(resp, "model", config.MODEL),
        "request_id": getattr(resp, "_request_id", None),
        "stop_reason": resp.stop_reason,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost_usd": cost_usd(in_tok, out_tok),
    })
    if resp.stop_reason == "refusal":
        details = getattr(resp, "stop_details", None)
        cat = getattr(details, "category", None) if details else None
        return AIResult(ok=False, error=f"Model declined (refusal{', ' + cat if cat else ''})", meta=meta)
    if resp.stop_reason == "max_tokens":
        return AIResult(ok=False, error="Output hit max_tokens; result may not match the schema", meta=meta)
    parsed = getattr(resp, "parsed_output", None)
    if parsed is None:
        return AIResult(ok=False, error="No parsed output in the response", meta=meta)
    meta["raw"] = parsed.model_dump()
    return AIResult(ok=True, parsed=parsed, meta=meta)
