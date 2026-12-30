"""Model backends. Each takes a system prompt, the user text and an optional JSON schema,
and returns a Reply. Collected text is untrusted, so no backend gives the model any tools."""
import json
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field

TIMEOUT = 900

# Short names used in watch.toml, as the claude CLI accepts them, and the Claude API model
# each one means for the anthropic-api backend. Override or extend with [models.ids].
MODEL_IDS = {
    "sonnet": "claude-sonnet-5-6",
    "opus": "claude-opus-5-6",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
}

# USD per million tokens: base input, 5-minute cache write, cache read, output.
# Override or extend with [models.prices."<model id>"].
PRICES = {
    "claude-sonnet-5-6": {"input": 2.00, "cache_write": 2.50, "cache_read": 0.10, "output": 10.00},
    "claude-opus-5-6": {"input": 4.00, "cache_write": 5.00, "cache_read": 0.20, "output": 20.00},
    "claude-haiku-5-5": {"input": 0.10, "cache_write": 0.125, "cache_read": 0.01, "output": 0.50},
    "claude-fable-5-2": {"input": 8.00, "cache_write": 10.00, "cache_read": 0.20, "output": 40.00},
}

_USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


@dataclass
class Reply:
    answer: object
    cost_usd: float = 0.0
    usage: dict = field(default_factory=dict)


def _usage(raw):
    raw = raw or {}
    get = raw.get if isinstance(raw, dict) else (lambda k, d=None: getattr(raw, k, d))
    return {k: int(get(k, 0) or 0) for k in _USAGE_KEYS}


class ClaudeCLI:
    """A headless `claude -p` call with no tools, MCP servers, slash commands or saved session."""

    name = "claude-cli"

    def __init__(self, cfg=None):
        pass

    def ask(self, system, text, *, model, schema=None, timeout=TIMEOUT):
        claude = shutil.which("claude")
        if not claude:
            raise RuntimeError("the `claude` command is not on PATH")
        cmd = [
            claude, "-p", "Do what the system prompt says with the input on stdin.",
            "--system-prompt", system,
            # Collected text is untrusted, so the model gets nothing it could act with.
            "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
            "--no-session-persistence", "--model", model, "--output-format", "json",
        ]
        if schema:
            cmd += ["--json-schema", json.dumps(schema)]
        proc = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout)
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise RuntimeError(f"claude failed: {proc.stderr.strip() or proc.stdout.strip()[:300]}")
        if out.get("is_error"):
            raise RuntimeError(f"claude failed: {out.get('result')}")
        answer = out.get("structured_output") if schema else out.get("result")
        if answer is None:
            raise RuntimeError("claude returned no answer")
        return Reply(answer, out.get("total_cost_usd") or 0.0, _usage(out.get("usage")))


def strict_schema(schema):
    """A copy of schema with additionalProperties false on every object, as the API requires."""
    if isinstance(schema, list):
        return [strict_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: strict_schema(v) for k, v in schema.items()}
    if out.get("type") == "object":
        out.setdefault("additionalProperties", False)
    return out


class AnthropicAPI:
    """The Claude API through the official SDK. The key comes from ANTHROPIC_API_KEY."""

    name = "anthropic-api"

    def __init__(self, cfg=None, client=None):
        models = (cfg or {}).get("models", {})
        self.ids = {**MODEL_IDS, **models.get("ids", {})}
        self.prices = {**PRICES, **models.get("prices", {})}
        self.max_tokens = int(models.get("max_tokens", 64000))
        self.max_retries = int(models.get("max_retries", 6))
        self._client = client
        self._lock = threading.Lock()

    def model_id(self, model):
        return self.ids.get(model, model)

    def client(self):
        with self._lock:
            if self._client is None:
                try:
                    import anthropic
                except ImportError:
                    raise RuntimeError("the anthropic-api backend needs the SDK: install otea[api]") from None
                if not os.environ.get("ANTHROPIC_API_KEY"):
                    raise RuntimeError("set ANTHROPIC_API_KEY to use the anthropic-api backend")
                # The SDK retries rate limits, overloads and server errors with exponential
                # backoff, and honours the retry-after header.
                self._client = anthropic.Anthropic(max_retries=self.max_retries, timeout=TIMEOUT)
            return self._client

    def cost(self, model_id, usage):
        price = self.prices.get(model_id)
        if not price:
            return 0.0
        return (usage["input_tokens"] * price["input"]
                + usage["cache_creation_input_tokens"] * price["cache_write"]
                + usage["cache_read_input_tokens"] * price["cache_read"]
                + usage["output_tokens"] * price["output"]) / 1_000_000

    def ask(self, system, text, *, model, schema=None, timeout=TIMEOUT):
        model_id = self.model_id(model)
        params = {
            "model": model_id,
            "max_tokens": self.max_tokens,
            # The system prompt repeats across batches, so it is cached.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": text}],
        }
        if schema:
            params["output_config"] = {"format": {"type": "json_schema", "schema": strict_schema(schema)}}
        # No tools are sent: the model can only answer.
        with self.client().messages.stream(**params) as stream:
            message = stream.get_final_message()
        usage = _usage(message.usage)
        spent = self.cost(model_id, usage)
        if message.stop_reason != "end_turn":
            raise RuntimeError(f"the API stopped with {message.stop_reason} instead of finishing the answer")
        body = "".join(b.text for b in message.content if b.type == "text")
        if schema:
            try:
                answer = json.loads(body)
            except json.JSONDecodeError:
                raise RuntimeError(f"the API returned text that is not JSON: {body[:200]}")
        else:
            answer = body
        if answer in (None, ""):
            raise RuntimeError("the API returned no answer")
        return Reply(answer, spent, usage)


BACKENDS = {ClaudeCLI.name: ClaudeCLI, AnthropicAPI.name: AnthropicAPI}


def backend(cfg):
    return BACKENDS[cfg["models"]["backend"]](cfg)
