import asyncio
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_agent_loop import FakeClient, FakeHands, RecUI, message, text, tool

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.tools import mac

FAKE_CAPTURE = """#!/bin/sh
for last; do :; done
trap 'echo video > "$last"; exit 0' INT
while :; do sleep 0.1; done
"""


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = root / "fake-screencapture"
        self.fake.write_text(FAKE_CAPTURE)
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.old = (mac.SCREENCAPTURE, mac.RECORDINGS)
        mac.SCREENCAPTURE, mac.RECORDINGS = str(self.fake), root / "recordings"
        self.cfg = Config(home=root / "home")
        self.cfg.home.mkdir()
        self.tool = mac.SystemTool()

    def tearDown(self):
        mac.SCREENCAPTURE, mac.RECORDINGS = self.old
        self.tmp.cleanup()

    def ctx(self, hands=None):
        return SimpleNamespace(cfg=self.cfg, hands=hands, strict=False)

    def go(self, inp, hands=None):
        return asyncio.run(self.tool.run(inp, self.ctx(hands)))

    def test_start_stop_saves_the_video(self):
        async def flow():
            started = await self.tool.run({"action": "record_start"}, self.ctx())
            again = await self.tool.run({"action": "record_start"}, self.ctx())
            status = await self.tool.run({"action": "record_status"}, self.ctx())
            stopped = await self.tool.run({"action": "record_stop"}, self.ctx())
            return started, again, status, stopped
        started, again, status, stopped = asyncio.run(flow())
        self.assertTrue(started.ok, started.content)
        self.assertIn("Already recording", again.content)
        self.assertIn("Recording to", status.content)
        self.assertTrue(stopped.ok, stopped.content)
        self.assertEqual(len(stopped.created), 1)
        self.assertTrue(Path(stopped.created[0]).exists())
        self.assertIn("Nothing is being recorded", self.go({"action": "record_stop"}).content)

    def test_stop_without_recording(self):
        out = self.go({"action": "record_stop"})
        self.assertIn("Nothing is being recorded", out.content)

    def test_video_text_formats_moments(self):
        class Hands:
            async def call(self, method, _timeout=60, **p):
                assert method == "media.video_text"
                return {"duration": 84.2, "every": 2, "frames": [
                    {"t": 0, "lines": ["Acme console", "Servers"], "new": ["Acme console", "Servers"]},
                    {"t": 14, "lines": ["staging-eu", "192.0.2.10"], "new": ["staging-eu", "192.0.2.10"]},
                    {"t": 71, "lines": ["Redeploy", "Version 2.4.1"], "new": ["Version 2.4.1"]}]}
        video = Path(self.tmp.name) / "demo.mov"
        video.write_text("x")
        out = self.go({"action": "video_text", "path": str(video)}, Hands())
        self.assertIn("84 s of video", out.content)
        self.assertIn("[0:14] staging-eu | 192.0.2.10", out.content)
        self.assertIn("[1:11] Version 2.4.1", out.content)

    def test_recording_actions_need_no_approval(self):
        for action in ("record_start", "record_stop", "record_status", "video_text"):
            prep = asyncio.run(self.tool.prepare({"action": action}, self.ctx()))
            self.assertFalse(prep.assessment.needs_approval, action)


class RecapFilesTests(unittest.TestCase):
    def test_saved_files_are_carried_to_the_next_turn(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(home=Path(d))
            cfg.backend, cfg.fast_path = "api", False
            mem = Memory(cfg.home)
            client = FakeClient([
                message([tool("skill", {"action": "save", "name": "deploy-demo", "description": "Deploy a branch",
                                        "instructions": "1. Open the dashboard"}, "s1")], "tool_use"),
                message([text("Saved.")]),
            ])
            agent = Agent(cfg, FakeHands(), mem, client)
            asyncio.run(agent.run_task("t1", "s1", "save it as a skill", None, RecUI()))
            recap = agent.recap_text(agent.sessions["s1"])
            self.assertIn("Files Jarvis saved:", recap)
            self.assertIn("deploy-demo", recap)
            mem.db.close()


if __name__ == "__main__":
    unittest.main()
