import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx2 as httpx
import openai

from jarvis.agent import Agent
from jarvis.backends.openai_compat import uses_responses
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers import PROVIDERS

from test_agent_loop import FakeHands
from test_stream_tools import LogUI

REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "SECRET"}
KEYS = {"OPENAI_API_KEY": "k", "GROQ_API_KEY": "k", "GEMINI_API_KEY": "k"}


def wait_args(s=0.01):
    return json.dumps({"action": "wait", "duration": s})


def call(cid, args=None, name="computer", status="completed"):
    return {"type": "function_call", "id": "fc_" + cid, "call_id": cid, "name": name, "arguments": args or wait_args(), "status": status}


def say(t, phase="final_answer"):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "phase": phase,
            "content": [{"type": "output_text", "text": t, "annotations": []}]}


def response(*output, status="completed", **extra):
    return {"id": "resp_1", "object": "response", "created_at": 1, "model": "gpt-6-luna", "status": status, "output": list(output),
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 0}, "output_tokens": 7,
                      "output_tokens_details": {"reasoning_tokens": 3}, "total_tokens": 107}, **extra}


def events(*output, end="response.completed", **extra):
    out = []
    for i, it in enumerate(output):
        if it["type"] == "message":
            t = it["content"][0]["text"]
            out += [{"type": "response.output_text.delta", "output_index": i, "content_index": 0, "item_id": "m", "delta": t},
                    {"type": "response.output_text.done", "output_index": i, "content_index": 0, "item_id": "m", "text": t}]
        out.append({"type": "response.output_item.done", "output_index": i, "item": it})
    return out + ([{"type": end, "response": response(*output, **extra)}] if end else [])


def chunk(finish=None, usage=None, **delta):
    return {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [] if usage else [{"index": 0, "delta": delta, "finish_reason": finish}], **({"usage": usage} if usage else {})}


def tc(index=None, cid=None, name=None, args=None, **extra):
    return {**({} if index is None else {"index": index}), **({"id": cid, "type": "function"} if cid is not None else {}),
            "function": {k: v for k, v in (("name", name), ("arguments", args)) if v is not None}, **extra}


CHAT_DONE = [chunk(content="Done."), chunk("stop"), chunk(usage={"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55})]


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(home=Path(self.tmp.name))
        self.cfg.instant_commands = False
        self.mem = Memory(self.cfg.home)
        self.log, self.sent = [], []
        env = mock.patch.dict(os.environ, KEYS)
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def agent(self, provider, replies):
        """`replies`: a list of stream events, a dict (plain JSON body), or (status, error message)."""
        self.cfg.provider, self.cfg.models = provider, {provider: "m"}
        a = Agent(self.cfg, FakeHands(), self.mem, None)
        replies = list(replies)

        def handler(req):
            self.sent.append((req.url.path, json.loads(req.content)))
            r = replies.pop(0)
            if isinstance(r, tuple):
                return httpx.Response(r[0], json={"error": {"message": r[1]}})
            if isinstance(r, dict):
                return httpx.Response(200, json=r)

            async def body():
                for ev in r:
                    yield f"data: {json.dumps(ev)}\n\n".encode()
                    await asyncio.sleep(0.04)
                self.log.append("stream end")
                yield b"data: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

        a.oa.client = openai.AsyncOpenAI(base_url=a.selection.base_url, api_key="k", max_retries=0,
                                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return a

    def run_task(self, provider, *replies):
        self.a = self.agent(provider, replies)
        self.ui = LogUI(self.log)
        return asyncio.run(self.a.run_task("t1", "s1", "wait a moment", None, self.ui))

    def steps(self):
        return [x for x in self.log if x.startswith("step.start")]

    def assert_early(self, early=True):
        first, end = self.log.index("step.start Wait 0.01s"), self.log.index("stream end")
        (self.assertLess if early else self.assertGreater)(first, end)

    # --- OpenAI, Responses API ---

    def test_only_openai_itself_uses_responses(self):
        self.assertEqual([p.id for p in PROVIDERS if uses_responses(p.base_url)], ["openai"])
        self.assertTrue(uses_responses("https://eu.api.openai.com/v1"))
        self.assertFalse(uses_responses("https://api.openai.com.example.net/v1"))

    def test_openai_starts_tools_early_and_replays_reasoning(self):
        first = [REASONING, say("Waiting.", "commentary"), call("c1"), call("c2")]
        r = self.run_task("openai", events(*first), events(say("Done.")))
        self.assertEqual((r["status"], r["answer"]), ("completed", "Done."))
        self.assert_early()
        self.assertEqual(len(self.steps()), 2)
        (path, a), (_, b) = self.sent
        self.assertEqual(path, "/v1/responses")
        self.assertEqual((a["store"], a["stream"]), (False, True))
        self.assertNotIn("stream_options", a)
        self.assertTrue(all(t["type"] == "function" and t["name"] and t["strict"] is False for t in a["tools"]))
        added = b["input"][len(a["input"]):]
        self.assertEqual(added[:4], first)
        self.assertEqual([x["call_id"] for x in added[4:6]], ["c1", "c2"])
        self.assertEqual(self.ui.events[0], ("narration", {"text": "Waiting.", "delta": True}))
        self.assertEqual(r["timing"]["model_calls"], 2)
        self.assertIsNotNone(r["timing"]["first_token_ms"])

    def test_early_start_can_be_turned_off(self):
        self.cfg.stream_tools = False
        r = self.run_task("openai", events(call("c1")), events(say("Done.")))
        self.assertEqual(r["status"], "completed")
        self.assert_early(False)

    def test_cut_off_replies_fail(self):
        half = call("c1", '{"action": "wa', status="incomplete")
        r = self.run_task("openai", events(half, end="response.incomplete", status="incomplete",
                                           incomplete_details={"reason": "max_output_tokens"}))
        self.assertEqual(r["status"], "failed")
        self.assertIn("max_output_tokens", r["answer"])
        r = self.run_task("openai", events(say("Hel"), end=None))
        self.assertEqual(r["status"], "failed")
        self.assertIn("closed before", r["answer"])
        self.assertEqual(self.steps(), [])

    def test_account_that_cannot_stream(self):
        r = self.run_task("openai", (400, "Your organization must be verified to stream this model."),
                          response(call("c1")), response(say("Done.")))
        self.assertEqual((r["status"], r["answer"]), ("completed", "Done."))
        self.assertEqual([b.get("stream") for _, b in self.sent], [True, None, None])

    def test_other_errors_are_not_retried(self):
        r = self.run_task("openai", (400, "Upstream said no."))
        self.assertEqual(r["status"], "failed")
        self.assertEqual(len(self.sent), 1)

    # --- everyone else, Chat Completions ---

    def test_chat_starts_a_tool_when_the_next_one_begins(self):
        half = len(wait_args()) // 2
        r = self.run_task("groq", [chunk(content="Waiting."), chunk(tool_calls=[tc(0, "a", "computer", "")]),
                                   chunk(tool_calls=[tc(0, args=wait_args()[:half])]), chunk(tool_calls=[tc(0, args=wait_args()[half:])]),
                                   chunk(tool_calls=[tc(1, "b", "computer", wait_args())]), chunk("tool_calls")], CHAT_DONE)
        self.assertEqual((r["status"], r["answer"]), ("completed", "Done."))
        self.assert_early()
        self.assertEqual(len(self.steps()), 2)
        path, body = self.sent[1]
        self.assertTrue(path.endswith("/chat/completions"))
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertEqual([m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"], ["a", "b"])
        self.assertEqual(self.a.selection.provider.max_images, 3)

    def test_gemini_calls_without_index_and_with_signature(self):
        sig = {"google": {"thought_signature": "SIG"}}
        r = self.run_task("gemini", [chunk(tool_calls=[tc(None, "0", "computer", wait_args(), extra_content=sig),
                                                       tc(None, "0", "computer", wait_args())]), chunk("tool_calls")], CHAT_DONE)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(len(self.steps()), 2)
        calls = next(m for m in self.sent[1][1]["messages"] if m.get("tool_calls"))["tool_calls"]
        self.assertEqual(calls[0]["extra_content"], sig)
        self.assertNotIn("extra_content", calls[1])
        self.assertEqual(len({c["id"] for c in calls}), 2)

    def test_chat_server_without_stream_options(self):
        r = self.run_task("groq", (400, "Unknown parameter: stream_options"), CHAT_DONE)
        self.assertEqual(r["status"], "completed")
        self.assertNotIn("stream_options", self.sent[1][1])
        self.assertTrue(self.sent[1][1]["stream"])

    def test_chat_stream_that_drops_mid_call(self):
        r = self.run_task("groq", [chunk(tool_calls=[tc(0, "a", "computer", '{"action": "wa')])])
        self.assertEqual(r["status"], "failed")
        self.assertEqual(self.steps(), [])

    # --- screenshots ---

    def images_per_request(self, provider, one, last):
        shot = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}]
        with mock.patch("jarvis.tools.computer.Computer.execute", new=mock.AsyncMock(return_value=shot)):
            r = self.run_task(provider, *[one(i) for i in range(10)], last)
        self.assertEqual(r["status"], "completed")
        return [json.dumps(b).count("data:image/") for _, b in self.sent]

    def test_screenshots_are_trimmed_in_batches(self):
        n = self.images_per_request("openai", lambda i: events(call(f"c{i}", '{"action": "screenshot"}')), events(say("Done.")))
        self.assertEqual(n, [0, 1, 2, 3, 4, 5, 6, 7, 8, 3, 4])

    def test_groq_never_gets_more_images_than_it_accepts(self):
        n = self.images_per_request("groq", lambda i: [chunk(tool_calls=[tc(0, f"c{i}", "computer", '{"action": "screenshot"}')]),
                                                       chunk("tool_calls")], CHAT_DONE)
        self.assertEqual(max(n), 3)

    def test_ping(self):
        a = self.agent("openai", [response(say("OK"))])
        self.assertEqual(asyncio.run(a.oa.ping("gpt-6-luna", "Say OK")), "OK")
        self.assertEqual(self.sent[0][0], "/v1/responses")


if __name__ == "__main__":
    unittest.main()
