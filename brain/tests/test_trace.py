import base64
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis import sandbox
from jarvis.trace import CCTraceBuilder, NullTrace, Tracer, image_size
from jarvis import prompts
from jarvis.trace_report import Trace, build_session_report

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 1512, 982) + b"\x08\x02\x00\x00\x00" + b"\x00" * 40
JPEG = (b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
        + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, 640, 1024) + b"\x00" * 12 + b"\xff\xd9")


def image_block(raw: bytes, media: str = "image/png") -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": base64.b64encode(raw).decode()}}


class TraceStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.tracer = Tracer(self.home, SimpleNamespace(trace_llm=True, trace_keep_days=14))

    def tearDown(self):
        self.tmp.cleanup()

    def records(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_image_sizes(self):
        self.assertEqual(image_size(PNG), (1512, 982))
        self.assertEqual(image_size(JPEG), (1024, 640))
        self.assertIsNone(image_size(b"not an image"))

    def test_repeated_context_is_stored_once(self):
        tr = self.tracer.start("t1", text="skip the ad", kind="command")
        system = [{"type": "text", "text": "You are Jarvis. " * 40}]
        tools = [{"name": "browser", "description": "Operate web pages " * 30, "input_schema": {"type": "object"}}]
        page = "[12] button \"Skip Ad\"\n" * 400
        msgs = [{"role": "user", "content": [{"type": "text", "text": "skip the ad " * 30}]}]
        tr.call(model="m", system=system, tools=tools, messages=msgs,
                response={"content": [{"type": "tool_use", "id": "a1", "name": "browser", "input": {"action": "read"}}]},
                usage={"input": 900, "cache_write": 3000, "cache_read": 0, "output": 40})
        msgs = msgs + [{"role": "assistant", "content": [{"type": "tool_use", "id": "a1", "name": "browser", "input": {"action": "read"}}]},
                       {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a1",
                                                     "content": [{"type": "text", "text": page}, image_block(PNG)]}]}]
        tr.call(model="m", system=system, tools=tools, messages=msgs, response={"content": [{"type": "text", "text": "Skipped."}]},
                usage={"input": 7000, "cache_write": 200, "cache_read": 3000, "output": 12})
        tr.close(status="completed", answer="Skipped.", usage={"input": 7900}, steps=1, seconds=3.2)
        recs = self.records(tr.path)
        blobs = [r for r in recs if r["t"] == "blob"]
        self.assertEqual(len([b for b in blobs if b.get("text") == page]), 1)
        self.assertEqual(len([b for b in blobs if b["kind"] == "json"]), 1)
        imgs = [b for b in blobs if b["kind"] == "image"]
        self.assertEqual((imgs[0]["w"], imgs[0]["h"]), (1512, 982))
        self.assertTrue((tr.dir / imgs[0]["file"]).exists())
        self.assertEqual(len([r for r in recs if r["t"] == "msg"]), 3)
        calls = [r for r in recs if r["t"] == "call"]
        self.assertEqual([len(c["messages"]) for c in calls], [1, 3])
        self.assertEqual(calls[1]["usage"]["cache_read"], 3000)
        self.assertEqual(oct(os.stat(tr.path).st_mode & 0o777), "0o600")

    def test_report_attributes_content_to_tools(self):
        tr = self.tracer.start("t2", text="what's on this page", kind="command")
        msgs = [{"role": "user", "content": [{"type": "text", "text": "summarize"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "b1", "name": "browser", "input": {"action": "read"}},
                                                  {"type": "tool_use", "id": "c1", "name": "screenshot", "input": {},
                                                   "toolset_name": "computer"},
                                                  {"type": "tool_use", "id": "u1", "name": "ui", "input": {"action": "snapshot"}}]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "b1", "content": "P" * 5000},
                    {"type": "tool_result", "tool_use_id": "c1", "content": [image_block(JPEG, "image/jpeg")]},
                    {"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": "A" * 2000}]}]}]
        tr.call(model="claude", system=[{"type": "text", "text": "S" * 300}], tools=[{"name": "browser"}], messages=msgs,
                response={"content": [{"type": "text", "text": "It's a news page."}], "stop_reason": "end_turn"},
                usage={"input": 12, "cache_write": 0, "cache_read": 9000, "output": 30})
        tr.close(status="completed", answer="It's a news page.", usage={"input": 12, "cache_read": 9000, "output": 30})
        t = Trace(tr.path)
        comp, images = t.composition(t.calls[0])
        self.assertEqual(comp["browser"], 5000)
        self.assertEqual(comp["ui"], 2000)
        self.assertEqual(comp["system"], 300)
        self.assertEqual(len(images), 1)
        page = build_session_report([tr.path], self.tracer.root, "t2").read_text()
        self.assertIn("browser · read", page)
        self.assertIn("ui · snapshot", page)
        self.assertIn("Screenshot from computer", page)
        self.assertIn("9,000", page)
        self.assertIn(f"../{tr.dir.name}/img/", page)

    def test_openai_format(self):
        tr = self.tracer.start("t3", text="x")
        req = [{"role": "system", "content": "sys " * 100},
               {"role": "user", "content": [{"type": "text", "text": "open it"},
                                            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}]},
               {"role": "assistant", "content": None, "tool_calls": [{"id": "k1", "type": "function",
                                                                      "function": {"name": "shell", "arguments": '{"command": "ls"}'}}]},
               {"role": "tool", "tool_call_id": "k1", "content": "file\n" * 100}]
        tr.call(model="gpt", tools=[{"type": "function", "function": {"name": "shell"}}], messages=req,
                response={"role": "assistant", "content": "done"}, usage={"input": 500, "output": 3})
        tr.close(status="completed")
        t = Trace(tr.path)
        comp, images = t.composition(t.calls[0])
        self.assertEqual(comp["system"], 400)
        self.assertEqual(comp["shell"], 500)
        self.assertEqual(len(images), 1)
        self.assertEqual(t.tool_names_of(t.calls[0]), ["shell"])

    def test_disabled_and_cleanup(self):
        off = Tracer(self.home, SimpleNamespace(trace_llm=False, trace_keep_days=14))
        self.assertIsInstance(off.start("x"), NullTrace)
        old = self.tracer.root / "2020-01-01"
        old.mkdir(parents=True)
        (old / "a.jsonl").write_text("{}")
        tr = self.tracer.start("fresh")
        tr.close(status="completed")
        self.assertEqual(self.tracer.cleanup(14), 1)
        self.assertFalse(old.exists())
        self.assertEqual(self.tracer.find("fresh"), tr.path)
        self.assertIsNone(self.tracer.find("../etc/passwd"))
        self.assertEqual(self.tracer.info()["traces"], 1)
        self.tracer.clear()
        self.assertEqual(self.tracer.info()["traces"], 0)

    def test_conversation_report_shows_carry_over(self):
        sys_ = [{"type": "text", "text": "S" * 500}]
        tools = [{"name": "browser", "description": "D" * 300}]
        t1 = self.tracer.start("c1", session_id="S1", text="open example.com")
        t1.call(model="m", system=sys_, tools=tools,
                messages=[{"role": "user", "content": [{"type": "text", "text": prompts.user_turn("open example.com", {"app": "Chrome"})}]}],
                response={"content": [{"type": "text", "text": "Opened."}]}, usage={"input": 10, "cache_write": 5000, "output": 9})
        t1.close(status="completed", usage={"input": 10, "cache_write": 5000, "output": 9})
        recap = "[13:01] User: open example.com\n  Jarvis did: Open web page\n  Jarvis answered: Opened."
        t2 = self.tracer.start("c2", session_id="S1", text="now summarize it")
        t2.call(model="m", system=sys_, tools=tools,
                messages=[{"role": "user", "content": [{"type": "text", "text": prompts.user_turn("now summarize it",
                                                                                                {"recap": recap, "app": "Chrome"})}]}],
                response={"content": [{"type": "text", "text": "Summary."}]}, usage={"input": 12, "cache_read": 5000, "output": 20})
        t2.close(status="completed", usage={"input": 12, "cache_read": 5000, "output": 20})
        self.tracer.start("x", session_id="S2", text="other").close(status="completed")
        paths = self.tracer.find_session("S1")
        self.assertEqual(sorted(p.stem for p in paths), ["c1", "c2"])
        second = Trace(t2.path)
        self.assertEqual(second.recap(), recap)
        comp, _ = second.composition(second.calls[0])
        self.assertEqual(comp["recap"], len(recap))
        self.assertEqual(comp["request"], len("now summarize it"))
        self.assertGreater(comp["context"], 0)
        self.assertEqual(Trace(t1.path).recap(), "")
        page = build_session_report(paths, self.tracer.root, "S1").read_text()
        self.assertIn("You · turn 2", page)
        self.assertIn("Carried from earlier turns", page)
        self.assertIn("13:01] User: open example.com", page)
        self.assertEqual(page.count('class="model"'), 2)
        self.assertLess(page.index("open example.com"), page.index("now summarize it"))
        self.assertEqual(self.tracer.find_session("../x"), [])

    def test_sandbox_keeps_traces_private(self):
        self.assertIn("/traces", sandbox.build_profile("/tmp/jh", False, True, home="/tmp/h"))


class ClaudeCodeTraceTests(unittest.TestCase):
    def test_calls_rebuilt_from_stream(self):
        with tempfile.TemporaryDirectory() as d:
            tracer = Tracer(Path(d), SimpleNamespace(trace_llm=True, trace_keep_days=14))
            tr = tracer.start("cc1", text="read the page")
            tb = CCTraceBuilder(tr, "SYSTEM " * 50, "read the page", "sonnet")
            tb.set_tools([{"name": "mcp__jarvis__browser", "description": "pages", "inputSchema": {}}])
            events = [
                {"type": "system", "subtype": "init", "tools": ["mcp__jarvis__browser", "WebSearch"], "model": "claude-sonnet-5"},
                {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg1", "model": "claude-sonnet-5",
                    "usage": {"input_tokens": 4, "cache_creation_input_tokens": 9000, "cache_read_input_tokens": 0, "output_tokens": 1}}}},
                {"type": "assistant", "message": {"id": "msg1", "content": [
                    {"type": "tool_use", "id": "tu1", "name": "mcp__jarvis__browser", "input": {"action": "read"}}]}},
                {"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 61}}},
                {"type": "stream_event", "event": {"type": "message_stop"}},
                {"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "tu1", "content": [{"type": "text", "text": "PAGE " * 3000}]}]}},
                {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg2", "model": "claude-sonnet-5",
                    "usage": {"input_tokens": 3, "cache_creation_input_tokens": 4100, "cache_read_input_tokens": 9000, "output_tokens": 1}}}},
                {"type": "assistant", "message": {"id": "msg2", "content": [{"type": "text", "text": "Here's the summary."}]}},
                {"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 25}}},
                {"type": "result", "usage": {"input_tokens": 7}, "total_cost_usd": 0.02, "num_turns": 2},
            ]
            for ev in events:
                tb.feed(ev)
            tb.finish()
            tr.close(status="completed")
            t = Trace(tr.path)
            self.assertEqual(len(t.calls), 2)
            first, second = t.calls
            self.assertEqual(first["usage"], {"input": 4, "cache_write": 9000, "cache_read": 0, "output": 61})
            self.assertEqual(second["usage"]["cache_read"], 9000)
            self.assertEqual(len(first["messages"]), 1)
            self.assertEqual(len(second["messages"]), 3)
            comp, _ = t.composition(second)
            self.assertEqual(comp["browser"], len("PAGE " * 3000))
            self.assertEqual(t.tool_names_of(second), ["mcp__jarvis__browser"])
            page = build_session_report([tr.path], tracer.root, "cc1").read_text()
            self.assertIn("Claude-login mode", page)
            self.assertIn("Tool results sent to the model", page)
            self.assertIn("→ browser · read", page)
            self.assertLess(page.index("Model call 1"), page.index("Tool results sent to the model"))
            self.assertLess(page.index("Tool results sent to the model"), page.index("Model call 2"))
            self.assertTrue(any(e["t"] == "cc_result" for e in t.events))


if __name__ == "__main__":
    unittest.main()
