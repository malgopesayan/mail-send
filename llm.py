"""LLM router: Groq and NVIDIA (OpenAI-compatible) with an automatic fallback.

provider = "groq"   -> Groq only (all saved keys are rotated on rate limit)
provider = "nvidia" -> NVIDIA only
provider = "auto"   -> Groq first; when every Groq key errors, switch to NVIDIA.
                       During a Groq cooldown, NVIDIA is tried first, with Groq still available as backup.
"""
import time
import json
import re
from typing import Callable

from groq import Groq
from openai import OpenAI

import config

PROVIDERS = ("auto", "groq", "nvidia")
GROQ_COOLDOWN = 90          # seconds to skip Groq after all its keys failed (auto mode)

_groq_dead_until: dict[str, float] = {}     # per-user cooldown, keyed by uid


def json_object(text):
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I)
    decoder = json.JSONDecoder()
    cleaned = cleaned.strip()
    for match in re.finditer(r"\{", cleaned):
        try:
            value, _ = decoder.raw_decode(cleaned[match.start():])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    return None


def valid_json(obj, required_keys=()):
    if not obj or any(k not in obj for k in required_keys):
        return False
    if "is_job_post" in required_keys:
        if type(obj["is_job_post"]) is not bool:
            return False
        if obj["is_job_post"] and any(type(obj.get(k)) is not bool for k in ("is_direct_listing", "role_match")):
            return False
    return True


class LLMError(Exception):
    pass


def normalize_provider(p: str | None) -> str:
    p = (p or "auto").strip().lower()
    return p if p in PROVIDERS else "auto"


def nvidia_client(api_key: str) -> OpenAI:
    return OpenAI(base_url=config.NVIDIA_BASE_URL, api_key=api_key, timeout=90)


class LLM:
    """One per run. `complete()` returns the text of the reply."""

    def __init__(self, uid: str, settings: dict, secrets: dict, log: Callable | None = None):
        self.uid = uid
        self.provider = normalize_provider(settings.get("llm_provider"))
        self.groq_keys = [k for k in secrets.get("groq_keys", []) if k]
        self.nvidia_key = secrets.get("nvidia_key") or config.NVIDIA_API_KEY
        self.models = {
            ("groq", "chat"): settings.get("chat_model") or config.DEFAULT_CHAT_MODEL,
            ("groq", "vision"): settings.get("vision_model") or config.DEFAULT_VISION_MODEL,
            ("nvidia", "chat"): settings.get("nvidia_chat_model") or config.DEFAULT_NVIDIA_CHAT_MODEL,
            ("nvidia", "vision"): settings.get("nvidia_vision_model") or config.DEFAULT_NVIDIA_VISION_MODEL,
        }
        self.nvidia_thinking = bool(settings.get("nvidia_thinking", False))
        self.log = log or (lambda *a, **k: None)
        self.last_used = ""

    # ------------------------------------------------------------ setup ----
    def order(self) -> list[str]:
        have = {"groq": bool(self.groq_keys), "nvidia": bool(self.nvidia_key)}
        if self.provider == "auto":
            names = ["groq", "nvidia"]
            if time.time() < _groq_dead_until.get(self.uid, 0) and have["nvidia"]:
                names = ["nvidia", "groq"]  # NVIDIA first, but never strand a request if it fails
        else:
            names = [self.provider]
        return [n for n in names if have[n]]

    def ready(self) -> bool:
        return bool(self.groq_keys or self.nvidia_key) if self.provider == "auto" else bool(
            self.groq_keys if self.provider == "groq" else self.nvidia_key)

    def missing_message(self) -> str:
        if self.provider == "groq":
            return "Add a Groq API key in Settings first (or switch the AI provider to Auto / NVIDIA)."
        if self.provider == "nvidia":
            return "Add an NVIDIA API key in Settings first (or switch the AI provider to Auto / Groq)."
        return "Add a Groq or NVIDIA API key in Settings first."

    # --------------------------------------------------------- the call ----
    def complete(self, kind: str, messages, *, temperature=0.3, max_tokens=1024, json_mode=False, required_keys=()) -> str:
        """kind = 'chat' | 'vision'. `messages` may be a list, or a function(provider) -> list
        (needed for images, which NVIDIA wants smaller)."""
        order = self.order()
        if not order:
            raise LLMError(self.missing_message())
        errors = []
        for name in order:
            msgs = messages(name) if callable(messages) else messages
            try:
                text = (self._groq if name == "groq" else self._nvidia)(
                    kind, msgs, temperature, max_tokens, json_mode)
                if json_mode:
                    obj = json_object(text)
                    if not valid_json(obj, required_keys):
                        self.log(f"  ⚠ {name.upper()} returned invalid JSON; retrying with more output tokens", "warn")
                        retry_msgs = list(msgs) + [{"role": "user", "content": "Return one complete JSON object only. Use real JSON booleans, quoted strings and escaped newlines. Include all required fields. No markdown or reasoning."}]
                        text = (self._groq if name == "groq" else self._nvidia)(
                            kind, retry_msgs, 0.0, max(max_tokens, 3072), json_mode)
                        obj = json_object(text)
                    if not valid_json(obj, required_keys):
                        raise LLMError("invalid or incomplete JSON")
                    text = json.dumps(obj, ensure_ascii=False)
                if self.last_used and self.last_used != name:
                    self.log(f"  ↪ using {name.upper()}", "muted")
                self.last_used = name
                return text
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {str(exc)[:160]}")
                if name == "groq" and self.provider == "auto" and not isinstance(exc, LLMError):
                    _groq_dead_until[self.uid] = time.time() + GROQ_COOLDOWN
                if name != order[-1]:
                    self.log(f"  ⚠ {name.upper()} failed ({str(exc)[:100]}) → switching to {order[order.index(name) + 1].upper()}", "warn")
        raise LLMError(" | ".join(errors))

    def _groq(self, kind, messages, temperature, max_tokens, json_mode) -> str:
        last = None
        for _ in range(len(self.groq_keys)):
            key = self.groq_keys[0]
            try:
                kw = {"response_format": {"type": "json_object"}} if json_mode else {}
                r = Groq(api_key=key, timeout=60).chat.completions.create(
                    model=self.models[("groq", kind)], messages=messages,
                    temperature=temperature, max_completion_tokens=max_tokens, **kw)
                return r.choices[0].message.content or ""
            except Exception as exc:  # noqa: BLE001
                last = exc
                self.groq_keys.append(self.groq_keys.pop(0))      # rotate to the next key
        raise last or LLMError("no Groq key")

    def _nvidia(self, kind, messages, temperature, max_tokens, json_mode) -> str:
        # NVIDIA NIM doesn't reliably support response_format on every model; the prompts
        # already demand JSON and ai.parse_json() is tolerant, so it is not sent.
        r = nvidia_client(self.nvidia_key).chat.completions.create(
            model=self.models[("nvidia", kind)], messages=messages,
            temperature=temperature, max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": self.nvidia_thinking and not json_mode}})
        return r.choices[0].message.content or ""
