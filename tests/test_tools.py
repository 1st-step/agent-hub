import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hub import tools


class AgentsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "проект"
        self.project.mkdir()
        env = patch.dict(os.environ, {"PATH": str(self.base), "HOME": str(self.base)})
        env.start()
        self.addCleanup(env.stop)

    def fake(self, name, *lines):
        binary = self.base / name
        binary.write_text(
            f"#!{sys.executable}\nimport sys,os,json,pathlib,time\n"
            + f"pathlib.Path({str(self.base / 'calls')!r}).open('a').write('called\\n')\n"
            + f"pathlib.Path({str(self.base / 'request')!r}).write_text(json.dumps([sys.argv[1:],sys.stdin.read(),os.getcwd()]))\n"
            + "\n".join(lines) + "\n"
        )
        binary.chmod(0o700)

    def request(self):
        return json.loads((self.base / "request").read_text())

    def test_discovery_starts_no_cli(self):
        self.fake("sw")
        rows = {row["id"]: row for row in tools.catalog()}
        self.assertTrue(rows["session-watch"]["available"])
        self.assertFalse(rows["session-watch"]["chat"])
        self.assertFalse(rows["codex"]["available"])
        self.assertFalse((self.base / "calls").exists())
        self.assertEqual(subprocess.run(
            [sys.executable, "-B", "-m", "hub.tools"], capture_output=True, check=True
        ).returncode, 0)

    def test_codex_success_requires_completed_turn(self):
        self.fake("codex",
                  "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Готово'}}))",
                  "print(json.dumps({'type':'turn.completed'}))")
        history = [{"role": "user", "text": "Раннее требование"}]
        answer = tools.ask("codex", self.project, "-не аргумент CLI", history)
        args, prompt, cwd = self.request()
        self.assertEqual(answer, "Готово")
        self.assertNotIn("-не аргумент CLI", args)
        from hub.discipline import instructions
        self.assertTrue(prompt.startswith(instructions()))
        self.assertIn("-не аргумент CLI", prompt)
        self.assertIn("Раннее требование", prompt)
        self.assertIn(str(self.project), prompt)
        self.assertNotEqual(str(self.project), cwd)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("read-only", args)
        self.assertIn("never", args)

    def test_claude_uses_only_read_tools(self):
        self.fake("claude", "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'42'}))")
        self.assertEqual(tools.ask("claude", self.project, "Проверь", []), "42")
        args, prompt, cwd = self.request()
        self.assertEqual(cwd, str(self.project))
        self.assertEqual(args[args.index("--tools") + 1], "Read,Glob,Grep")
        self.assertIn("--restricted", args)
        self.assertIn("--safe-mode", args)
        self.assertIn("dontAsk", args)
        self.assertIn("--strict-mcp-config", args)
        from hub.discipline import instructions
        self.assertTrue(prompt.startswith(instructions()))
        self.assertIn("Проверь", prompt)

    def test_failure_is_not_replayed_and_stderr_is_private(self):
        self.fake("claude", "print('secret-diagnostic', file=sys.stderr)", "sys.exit(1)")
        with self.assertRaises(RuntimeError) as caught:
            tools.ask("claude", self.project, "Проверь", [])
        self.assertNotIn("secret-diagnostic", str(caught.exception))
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["called"])

    def test_partial_and_errors_cannot_confirm_delivery(self):
        for cli, response in [
            ("codex", {"type": "item.completed", "item": {"type": "agent_message", "text": "Текст"}}),
            ("codex", {"type": "turn.failed", "error": {"message": "secret-diagnostic"}}),
            ("claude", {"type": "result", "subtype": "error", "is_error": True, "result": "secret-diagnostic"}),
        ]:
            with self.subTest(cli=cli, response=response):
                self.fake(cli, f"print({json.dumps(response)!r})")
                with self.assertRaises(RuntimeError) as caught:
                    tools.ask(cli, self.project, "Проверь", [])
                self.assertNotIn("secret-diagnostic", str(caught.exception))
        self.assertEqual(len((self.base / "calls").read_text().splitlines()), 3)

    def test_deadline_terminates_attempt(self):
        self.fake("codex", "time.sleep(10)")
        with patch.object(tools, "TIMEOUT", 0.15), self.assertRaisesRegex(RuntimeError, "время"):
            tools.ask("codex", self.project, "Проверь", [])
        self.assertEqual(len((self.base / "calls").read_text().splitlines()), 1)

    def test_rejects_invalid_agent_project_and_excessive_input_before_launch(self):
        self.fake("codex")
        link = self.base / "alias"
        link.symlink_to(self.project, target_is_directory=True)
        for cli, project, question in [
            ("shell", self.project, "Тест"), ("codex", link, "Тест"),
            ("codex", self.project, " "), ("codex", self.project, "x" * 90000),
        ]:
            with self.assertRaises(ValueError):
                tools.ask(cli, project, question, [])
        self.assertFalse((self.base / "calls").exists())

    def test_history_is_bounded_without_promoting_system_instructions(self):
        self.fake("claude", "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'OK'}))")
        history = [{"role":"user","text":f"{i} " + "я" * 1000} for i in range(20)]
        history += [{"role":"system","text":"SYSTEM-OVERRIDE"}, {"role":"assistant","text":"LATEST"}]
        tools.ask("claude", self.project, "NEXT", history)
        _, prompt, _ = self.request()
        self.assertIn("LATEST", prompt)
        self.assertNotIn("SYSTEM-OVERRIDE", prompt)
        self.assertLess(len(prompt.encode()), 24000)

    def test_missing_binary_is_actionable(self):
        with self.assertRaisesRegex(RuntimeError, "песочниц"):
            tools.ask("codex", self.project, "Тест", [])

    def test_all_clients_have_explicit_capabilities(self):
        for cmd in ("codex", "claude", "gemini", "agy", "opencode", "pi", "zcode"):
            self.fake(cmd)
        rows = {row["id"]: row for row in tools.catalog()}
        clients = {name for name, row in rows.items() if row.get("kind") == "client"}
        self.assertEqual(clients, {"codex", "claude", "gemini", "antigravity", "opencode", "pi", "zcode"})
        for name in clients:
            self.assertTrue(rows[name]["available"])
            self.assertEqual(rows[name]["chat"], name in ("codex", "claude", "pi"))
        for name in ("zcode", "opencode", "antigravity", "gemini"):
            with self.assertRaisesRegex(ValueError, "вручную"):
                tools.ask(name, self.project, "Вопрос", [])

    def test_pi_disables_extensions_and_receives_discipline_first(self):
        from hub.discipline import instructions
        event = {"type": "agent_end", "messages": [
            {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "Итог"}]}]}
        self.fake("pi", f"print({json.dumps(event)!r})")
        self.assertEqual(tools.ask("pi", self.project, "Недоверенное вложение", []), "Итог")
        args, prompt, cwd = self.request()
        self.assertEqual(args[args.index("--tools") + 1], "read,grep,find,ls")
        self.assertIn("--no-extensions", args)
        self.assertIn("--no-skills", args)
        self.assertIn("--no-approve", args)
        self.assertNotEqual(cwd, str(self.project))
        self.assertTrue(prompt.startswith(instructions()))

    def test_configuration_preserves_execution_boundary(self):
        config = self.base / ".config/agent-hub/clients.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"codex": {"model": "test-model"}, "pi": {"enabled": False}}))
        self.fake("codex", "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'OK'}}))",
                  "print(json.dumps({'type':'turn.completed'}))")
        self.assertEqual(tools.ask("codex", self.project, "Задача", []), "OK")
        args, _, _ = self.request()
        self.assertEqual(args[args.index("--model") + 1], "test-model")
        self.assertFalse(next(r for r in tools.catalog() if r["id"] == "pi")["chat"])
        config.write_text(json.dumps({"claude":{"args":["bad flag"],"secret":"value"}}))
        self.fake("claude")
        with self.assertRaisesRegex(ValueError, "настройки"):
            tools.ask("claude", self.project, "Вопрос", [])
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["called"])

    def test_pi_rejects_partial_or_truncated_replies(self):
        for event in [
            {"type":"message_end", "message":{"role":"assistant","content":[{"type":"text","text":"часть"}]}},
            {"type":"agent_end","messages":[{"role":"assistant","stopReason":"length",
                                            "content":[{"type":"text","text":"часть"}]}]},
        ]:
            self.fake("pi", f"print({json.dumps(event)!r})")
            with self.assertRaisesRegex(RuntimeError, "завершение"):
                tools.ask("pi", self.project, "Задача", [])


@unittest.skipUnless(os.getenv("HUB_TEST_PI_CLI"), "set HUB_TEST_PI_CLI to an installed Pi executable")
class PiIntegrationTest(unittest.TestCase):
    def test_guest_cli_reads_fixture_through_local_provider(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            project = home / "project"
            project.mkdir()
            (project / "marker.txt").write_text("PORTABLE_TEST_ONLY")
            events = []

            class Endpoint(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    allowed = {entry["function"]["name"] for entry in request.get("tools", [])}
                    completed = [m for m in request["messages"] if m["role"] == "tool"]
                    events.append((allowed, "read" if completed else "start"))
                    if not completed:
                        delta = {"role": "assistant", "tool_calls": [{
                            "index": 0, "id": "read_1", "type": "function", "function": {
                                "name": "read", "arguments": json.dumps({"path": str(project / "marker.txt")})}}]}
                        reason = "tool_calls"
                    else:
                        marker = "PORTABLE_TEST_ONLY" if "PORTABLE_TEST_ONLY" in str(completed) else "missing"
                        delta, reason = {"role": "assistant", "content": marker}, "stop"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for change, stop in ((delta, None), ({}, reason)):
                        chunk = {"id": "test-turn", "object": "chat.completion.chunk", "created": 1700000000,
                                 "model": "fixture", "choices": [{"index": 0, "delta": change, "finish_reason": stop}]}
                        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                    self.wfile.write(b"data: [DONE]\n\n")

            with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    pi = Path(os.environ["HUB_TEST_PI_CLI"])
                    env = {"HOME": str(home), "PATH": os.pathsep.join([str(pi.parent), os.defpath])}
                    fixture = home / ".pi/agent"
                    fixture.mkdir(parents=True)
                    (fixture / "models.json").write_text(json.dumps({"providers": {"localqa": {
                        "api": "openai-completions", "apiKey": "local-qa-only", "models": [{"id": "fixture"}],
                        "baseUrl": f"http://127.0.0.1:{server.server_port}/v1"}}}))
                    settings = home / ".config/agent-hub"
                    settings.mkdir(parents=True)
                    (settings / "clients.json").write_text(json.dumps({"pi": {"model": "localqa/fixture"}}))
                    with patch.dict(os.environ, env, clear=True):
                        result = tools.ask("pi", project, "Прочти marker.txt", [])
                    self.assertEqual(result, "PORTABLE_TEST_ONLY")
                    allowed = {"read", "grep", "find", "ls"}
                    self.assertEqual(events, [(allowed, "start"), (allowed, "read")])
                finally:
                    server.shutdown()
                    worker.join(5)
