import json
import subprocess
import unittest
from unittest import mock

from otea import models

try:
    import anthropic
    import httpx2
except ImportError:
    anthropic = None

SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}}, "required": ["items"]}


class ClaudeCLI(unittest.TestCase):
    def run_cli(self, stdout, schema=SCHEMA):
        done = subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
        with mock.patch("shutil.which", return_value="/bin/claude"), \
                mock.patch("subprocess.run", return_value=done) as run:
            reply = models.ClaudeCLI().ask("system text", "untrusted text", model="sonnet", schema=schema)
        return reply, run

    def test_gives_the_model_no_tools(self):
        out = json.dumps({"structured_output": {"items": [{"id": 1}]}, "total_cost_usd": 0.12,
                          "usage": {"input_tokens": 5, "output_tokens": 7}})
        reply, run = self.run_cli(out)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--system-prompt") + 1], "system text")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertEqual(json.loads(cmd[cmd.index("--json-schema") + 1]), SCHEMA)
        # The collected text goes on stdin, never into the command line.
        self.assertEqual(run.call_args.kwargs["input"], "untrusted text")
        self.assertNotIn("untrusted text", cmd)
        self.assertEqual(reply.answer, {"items": [{"id": 1}]})
        self.assertEqual(reply.cost_usd, 0.12)
        self.assertEqual(reply.usage["output_tokens"], 7)

    def test_text_answer(self):
        reply, run = self.run_cli(json.dumps({"result": "# Brief", "total_cost_usd": 0.5}), schema=None)
        self.assertNotIn("--json-schema", run.call_args.args[0])
        self.assertEqual(reply.answer, "# Brief")

    def test_errors(self):
        for out, message in [("not json", "claude failed"),
                             (json.dumps({"is_error": True, "result": "limit"}), "limit"),
                             (json.dumps({"result": None}), "no answer")]:
            with self.subTest(out=out), self.assertRaisesRegex(RuntimeError, message):
                self.run_cli(out)

    def test_missing_cli(self):
        with mock.patch("shutil.which", return_value=None), self.assertRaisesRegex(RuntimeError, "PATH"):
            models.ClaudeCLI().ask("s", "t", model="sonnet")


def sse(text, stop="end_turn"):
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6", "content": [],
            "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 1, "cache_creation_input_tokens": 2000,
                      "cache_read_input_tokens": 3000}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                           "usage": {"output_tokens": 500}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)


@unittest.skipIf(anthropic is None, "the anthropic SDK is not installed")
class AnthropicAPI(unittest.TestCase):
    """The real SDK against a mocked HTTP transport: no network, no key."""

    def backend(self, responses, cfg=None):
        self.requests = []

        def handler(request):
            self.requests.append(json.loads(request.content))
            return responses.pop(0)

        client = anthropic.Anthropic(api_key="test-key", max_retries=3,
                                     http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
        return models.AnthropicAPI(cfg or {"models": {}}, client=client)

    def ok(self, text, stop="end_turn"):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=sse(text, stop))

    def test_structured_answer_with_cached_system_and_no_tools(self):
        b = self.backend([self.ok('{"items": [{"id": 4}]}')])
        reply = b.ask("system text", "untrusted text", model="sonnet", schema=SCHEMA)
        self.assertEqual(reply.answer, {"items": [{"id": 4}]})
        body = self.requests[0]
        self.assertEqual(body["model"], "claude-sonnet-5-6")
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)
        self.assertEqual(body["system"], [{"type": "text", "text": "system text", "cache_control": {"type": "ephemeral"}}])
        self.assertEqual(body["messages"], [{"role": "user", "content": "untrusted text"}])
        schema = body["output_config"]["format"]["schema"]
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(schema["properties"]["items"]["items"]["additionalProperties"])
        # 1000 input at $2, 2000 cache write at $2.50, 3000 cache read at $0.10, 500 output at $10 per MTok.
        self.assertAlmostEqual(reply.cost_usd, (1000 * 2 + 2000 * 2.5 + 3000 * 0.1 + 500 * 10) / 1e6)
        self.assertEqual(reply.usage, {"input_tokens": 1000, "cache_creation_input_tokens": 2000,
                                       "cache_read_input_tokens": 3000, "output_tokens": 500})

    def test_text_answer_has_no_output_format(self):
        b = self.backend([self.ok("# Brief")])
        reply = b.ask("s", "t", model="fable")
        self.assertEqual(reply.answer, "# Brief")
        self.assertEqual(self.requests[0]["model"], "claude-fable-5-2")
        self.assertNotIn("output_config", self.requests[0])

    def test_retries_rate_limits(self):
        limited = httpx2.Response(429, headers={"retry-after-ms": "1"},
                                  json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
        b = self.backend([limited, limited, self.ok('{"items": []}')])
        self.assertEqual(b.ask("s", "t", model="sonnet", schema=SCHEMA).answer, {"items": []})
        self.assertEqual(len(self.requests), 3)

    def test_model_ids_and_prices_are_overridable(self):
        cfg = {"models": {"ids": {"sonnet": "claude-sonnet-9"},
                          "prices": {"claude-sonnet-9": {"input": 1, "cache_write": 0, "cache_read": 0, "output": 0}}}}
        b = self.backend([self.ok("x")], cfg)
        reply = b.ask("s", "t", model="sonnet")
        self.assertEqual(self.requests[0]["model"], "claude-sonnet-9")
        self.assertAlmostEqual(reply.cost_usd, 1000 / 1e6)
        self.assertEqual(b.model_id("claude-opus-5-6"), "claude-opus-5-6")

    def test_unfinished_answers_fail(self):
        for stop in ("refusal", "max_tokens"):
            with self.subTest(stop=stop):
                b = self.backend([self.ok('{"items": [', stop)])
                with self.assertRaisesRegex(RuntimeError, stop):
                    b.ask("s", "t", model="sonnet", schema=SCHEMA)

    def test_needs_a_key(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(RuntimeError, "ANTHROPIC_API_KEY"):
            models.AnthropicAPI({"models": {}}).client()

    def test_chosen_in_config(self):
        self.assertIsInstance(models.backend({"models": {"backend": "anthropic-api"}}), models.AnthropicAPI)
        self.assertIsInstance(models.backend({"models": {"backend": "claude-cli"}}), models.ClaudeCLI)


class StrictSchema(unittest.TestCase):
    def test_adds_additional_properties_without_changing_the_input(self):
        out = models.strict_schema(SCHEMA)
        self.assertNotIn("additionalProperties", SCHEMA)
        self.assertFalse(out["additionalProperties"])
        self.assertEqual(out["properties"]["items"]["items"]["required"], ["id"])


if __name__ == "__main__":
    unittest.main()
