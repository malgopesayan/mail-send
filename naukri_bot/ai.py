"""NVIDIA-hosted LLM client (OpenAI-compatible API), used for form answers and self-healing."""
import json
import re
import time

from naukri_bot.util import logger


class AIError(Exception):
    pass


def extract_json(text: str):
    """Pull the first JSON object/array out of an LLM reply (handles ``` fences and chatter)."""
    if not text:
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    candidates = [fence.group(1)] if fence else []
    candidates.append(text)
    for cand in candidates:
        cand = cand.strip()
        try:
            return json.loads(cand)
        except Exception:
            pass
        for open_c, close_c in (("{", "}"), ("[", "]")):
            start = cand.find(open_c)
            while start != -1:
                depth = 0
                in_str = False
                esc = False
                for i in range(start, len(cand)):
                    ch = cand[i]
                    if in_str:
                        if esc: esc = False
                        elif ch == "\\": esc = True
                        elif ch == '"': in_str = False
                        continue
                    if ch == '"': in_str = True
                    elif ch == open_c: depth += 1
                    elif ch == close_c:
                        depth -= 1
                        if depth == 0:
                            try:
                                return json.loads(cand[start:i + 1])
                            except Exception:
                                break
                start = cand.find(open_c, start + 1)
    return None


class NvidiaClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg["ai"]
        self.enabled = bool(self.cfg.get("enabled") and self.cfg.get("api_key"))
        self._client = None
        self.calls = 0

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI
            self._client = OpenAI(base_url=self.cfg["base_url"], api_key=self.cfg["api_key"],
                                  timeout=self.cfg.get("timeout", 120), max_retries=0)
        return self._client

    def chat(self, user: str, system: str | None = None, max_tokens: int | None = None,
             thinking: bool | None = None, temperature: float | None = None) -> str:
        if not self.enabled:
            raise AIError("AI disabled or no NVIDIA api_key configured")
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})
        last = None
        for attempt in range(3):
            try:
                self.calls += 1
                stream = self.client.chat.completions.create(
                    model=self.cfg["model"],
                    messages=messages,
                    temperature=self.cfg.get("temperature", 0.2) if temperature is None else temperature,
                    top_p=self.cfg.get("top_p", 0.95),
                    max_tokens=max_tokens or self.cfg.get("max_tokens", 2048),
                    extra_body={"chat_template_kwargs": {
                        "enable_thinking": self.cfg.get("enable_thinking", False) if thinking is None else thinking}},
                    stream=True,
                )
                parts = []
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if getattr(delta, "content", None):
                        parts.append(delta.content)      # reasoning tokens (if any) are ignored
                out = "".join(parts).strip()
                if out:
                    return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
                last = AIError("empty response")
            except Exception as e:      # network, 429, 5xx ...
                last = e
                logger.info("AI call failed (%s: %s), attempt %d/3", type(e).__name__, str(e)[:120], attempt + 1)
            time.sleep(2 * (attempt + 1))
        raise AIError(f"AI request failed: {last}")

    def ask_json(self, user: str, system: str | None = None, **kw):
        txt = self.chat(user, system=(system or "") + "\nReply with a single valid JSON value only, no commentary.", **kw)
        data = extract_json(txt)
        if data is None:
            raise AIError(f"could not parse JSON from reply: {txt[:200]!r}")
        return data
