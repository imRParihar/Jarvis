import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from mcp.shared.auth import OAuthToken

from jarvis import connectors
from jarvis.connectors import CallbackServer, Conn, ConnectorHub, FileTokenStorage, build_tools, classify, read_only_sql
from jarvis.policy import DESTRUCTIVE, EXTERNAL, READ


def tool(name, read_only=None, destructive=None, schema=None):
    ann = SimpleNamespace(read_only_hint=read_only, destructive_hint=destructive) if read_only is not None or destructive is not None else None
    return SimpleNamespace(name=name, title=None, description=f"{name} tool", annotations=ann,
                           input_schema=schema or {"$schema": "x", "type": "object", "properties": {"q": {"type": "string"}}})


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.conn = Conn(cfg={"id": "jira", "name": "Jira"})

    def test_annotations_win(self):
        self.assertEqual(classify(self.conn, tool("createThing", read_only=True)).tier, READ)
        self.assertEqual(classify(self.conn, tool("frobnicate", destructive=True)).tier, EXTERNAL)

    def test_name_heuristics(self):
        self.assertEqual(classify(self.conn, tool("getJiraIssue")).tier, READ)
        self.assertEqual(classify(self.conn, tool("searchJiraIssuesUsingJql")).tier, READ)
        self.assertEqual(classify(self.conn, tool("addCommentToJiraIssue")).tier, EXTERNAL)
        self.assertEqual(classify(self.conn, tool("send_message")).tier, EXTERNAL)
        self.assertEqual(classify(self.conn, tool("deletePage")).tier, EXTERNAL)
        a = classify(self.conn, tool("editJiraIssue"))
        self.assertEqual(a.tier, DESTRUCTIVE)
        self.assertEqual(a.always_key, "mcp:jira:editJiraIssue")

    def test_read_only_sql(self):
        self.assertTrue(read_only_sql({"sql": "select count(*) from users"}))
        self.assertTrue(read_only_sql({"query": "  WITH x AS (select 1) SELECT * FROM x;"}))
        self.assertFalse(read_only_sql({"sql": "delete from users"}))
        self.assertFalse(read_only_sql({"sql": "with x as (delete from users returning *) select * from x"}))
        self.assertFalse(read_only_sql({"sql": "select 1; drop table users"}))
        self.assertFalse(read_only_sql({"sql": "select * into backup from users"}))
        self.assertFalse(read_only_sql({}))
        self.assertEqual(classify(self.conn, tool("run_query"), {"sql": "select 1"}).tier, READ)
        self.assertEqual(classify(self.conn, tool("run_query"), {"sql": "update t set a=1"}).tier, DESTRUCTIVE)


class BuildToolsTests(unittest.TestCase):
    def test_names_schema_and_dedupe(self):
        with tempfile.TemporaryDirectory() as d:
            hub = ConnectorHub(Path(d))
            c = Conn(cfg={"id": "db", "name": "DB"}, status="connected",
                     tools=[tool("list tables"), tool("x" * 80), tool("x" * 80 + "y")])
            hub.conns["db"] = c
            tools = build_tools(hub, {"shell"})
            names = [t.name for t in tools]
            self.assertEqual(names[0], "db__list_tables")
            self.assertTrue(all(len(n) <= connectors.MAX_NAME for n in names))
            self.assertEqual(len(set(names)), 3)
            self.assertNotIn("$schema", tools[0].input_schema)
            self.assertEqual(tools[0].input_schema["type"], "object")
            self.assertTrue(tools[0].description.startswith("[DB]"))
            c.cfg["enabled"] = False
            self.assertEqual(build_tools(hub, set()), [])
            self.assertEqual(build_tools(None, set()), [])


class LazyModeTests(unittest.TestCase):
    def test_big_connectors_go_through_gateway(self):
        with tempfile.TemporaryDirectory() as d:
            hub = ConnectorHub(Path(d))
            big = {"type": "object", "properties": {f"field{i}": {"type": "string", "description": "x" * 60} for i in range(20)}}
            hub.conns["jira"] = Conn(cfg={"id": "jira", "name": "Jira"}, status="connected",
                                     tools=[tool(f"getThing{i}", schema=big) for i in range(8)] + [tool("deleteThing", schema=big)])
            tools = build_tools(hub, set())
            self.assertEqual([t.name for t in tools], ["connector"])
            note = connectors.prompt_services(hub)
            self.assertIn("`connector` tool", note)
            self.assertIn("getThing0", note)
            gw = tools[0]
            prep = asyncio.run(gw.prepare({"action": "call", "connector": "jira", "tool": "deleteThing", "arguments": {}}, None))
            self.assertEqual(prep.assessment.tier, EXTERNAL)
            prep = asyncio.run(gw.prepare({"action": "describe", "connector": "jira", "tool": "deleteThing"}, None))
            self.assertEqual(prep.assessment.tier, READ)
            out = asyncio.run(gw.run({"action": "describe", "connector": "Jira", "tool": "getThing1"}, None))
            self.assertIn("input schema", out.content)
            self.assertNotIn("$schema", out.content)

    def test_small_connectors_stay_direct(self):
        with tempfile.TemporaryDirectory() as d:
            hub = ConnectorHub(Path(d))
            hub.conns["db"] = Conn(cfg={"id": "db", "name": "DB"}, status="connected", tools=[tool("list_tables")])
            self.assertEqual([t.name for t in build_tools(hub, set())], ["db__list_tables"])
            self.assertIn("db__<tool>", connectors.prompt_services(hub))
            hub.conns["db"].cfg["enabled"] = False
            self.assertEqual(connectors.prompt_services(hub), "")


class StoreTests(unittest.TestCase):
    def test_add_remove_and_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            hub = ConnectorHub(Path(d))
            e = hub.add({"id": "Notion!", "name": "Notion", "transport": "http", "url": "https://x", "auth": "oauth", "added": False})
            self.assertEqual(e["id"], "notion")
            self.assertNotIn("added", e)
            self.assertIn("notion", ConnectorHub(Path(d)).conns)
            st = FileTokenStorage(Path(d) / "oauth" / "notion.json")
            asyncio.run(st.set_tokens(OAuthToken(access_token="a", token_type="Bearer", refresh_token="r")))
            self.assertTrue(st.has_tokens())
            self.assertEqual(oct((Path(d) / "oauth" / "notion.json").stat().st_mode & 0o777), "0o600")
            self.assertEqual(asyncio.run(st.get_tokens()).refresh_token, "r")
            asyncio.run(hub.remove("notion"))
            self.assertFalse(st.has_tokens())
            self.assertNotIn("notion", ConnectorHub(Path(d)).conns)

    def test_import_from_claude(self):
        with tempfile.TemporaryDirectory() as d:
            fake_home = Path(d) / "home"
            fake_home.mkdir()
            (fake_home / ".claude.json").write_text(json.dumps({"mcpServers": {
                "team-db": {"type": "stdio", "command": "node", "args": ["s.mjs"], "env": {"A": "1"}},
                "remote": {"type": "http", "url": "https://mcp.example.com/mcp"},
            }}))
            hub = ConnectorHub(Path(d) / "jh")
            with mock.patch("jarvis.connectors.Path.home", return_value=fake_home):
                found = {f["id"]: f for f in hub.importable_from_claude()}
                self.assertEqual(found["team_db"]["command"], "node")
                self.assertEqual(found["remote"]["auth"], "oauth")
                hub.add(found["team_db"])
                self.assertNotIn("team_db", {f["id"] for f in hub.importable_from_claude()})


class CallbackTests(unittest.TestCase):
    def test_routes_code_by_state(self):
        async def go():
            with mock.patch.object(connectors, "CALLBACK_PORT", 38799):
                cb = CallbackServer()
                await cb.expect("https://auth.example.com/authorize?client_id=x&state=abc123")
                waiter = asyncio.create_task(cb.wait(timeout=5))
                reader, writer = await asyncio.open_connection("127.0.0.1", 38799)
                writer.write(b"GET /callback?code=CODE9&state=abc123 HTTP/1.1\r\nHost: localhost\r\n\r\n")
                await writer.drain()
                body = await reader.read()
                writer.close()
                result = await waiter
                cb.server.close()
                return body, result
        body, result = asyncio.run(go())
        self.assertIn(b"Jarvis is connected", body)
        self.assertEqual(result.code, "CODE9")
        self.assertEqual(result.state, "abc123")


if __name__ == "__main__":
    unittest.main()
