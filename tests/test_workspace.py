"""Portable workspace acceptance tests use an empty, temporary data directory."""
import json
import hashlib
import io
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from hub.workspace import Workspace, serve
from hub import backup


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = Workspace(self.root)

    def test_fresh_project_task_and_notes_survive_restart(self):
        self.assertEqual(self.workspace.summary()["projects"], [])
        self.workspace.mutate("project", {"name": "Проект"})
        item = self.workspace.mutate("task", {"project": "Проект", "text": "Собрать план"})
        self.workspace.mutate("complete", {"project": "Проект", "id": item["id"], "done": True})
        thread = self.workspace.mutate("thread", {"project": "Проект", "title": "Продолжение"})
        self.workspace.mutate("note", {"thread": thread["id"], "text": "Обсудить сроки"})
        restored = Workspace(self.root)
        self.assertTrue((self.root / "projects/Проект").is_dir())
        self.assertTrue(restored.project("Проект")["tasks"][0]["done"])
        self.assertEqual(restored.thread(thread["id"])["messages"][0]["text"], "Обсудить сроки")

    def restored(self, project="Проект"):
        directory = self.root / ".agents/state/web-chat/threads"
        directory.mkdir(parents=True, exist_ok=True)
        source = directory / "sample.json"
        source.write_text(json.dumps({"project_dir": "/previous/projects/" + project,
                                     "messages": [{"role": "assistant", "text": "<b>сохранено</b>"}]}))
        return source

    def test_original_thread_and_plans_survive_local_continuation(self):
        self.workspace.mutate("project", {"name": "Проект"})
        plans = self.root / "projects/Проект/_docs/tasks"
        plans.mkdir(parents=True)
        (plans / "goals.md").write_text("Завершить выпуск")
        source = self.restored()
        origin = hashlib.sha256("/previous/projects/Проект".encode()).hexdigest()
        (self.root / "portable/project-origins.json").write_text(json.dumps({"Проект": [origin]}))
        before = source.read_bytes()
        project = self.workspace.project("Проект")
        self.assertEqual(project["docs"]["goals"], "Завершить выпуск")
        tid = project["threads"][0]["id"]
        self.workspace.mutate("note", {"thread": tid, "text": "Проверить архив"})
        self.assertEqual([m["text"] for m in self.workspace.thread(tid)["messages"]],
                         ["<b>сохранено</b>", "Проверить архив"])
        self.assertEqual(source.read_bytes(), before)

    def test_duplicate_basename_does_not_bind_another_projects_history(self):
        self.workspace.mutate("project", {"name": "Проект"})
        source = self.restored()
        digest = hashlib.sha256("/another/place/Проект".encode()).hexdigest()
        (self.root / "portable/project-origins.json").write_text(json.dumps({"Проект": [digest]}))
        self.assertEqual(self.workspace.project("Проект")["threads"], [])
        lost = self.workspace.project("@archive")["threads"]
        self.assertEqual(len(lost), 1)
        self.assertEqual(self.workspace.thread(lost[0]["id"])["messages"][0]["text"], "<b>сохранено</b>")
        self.assertTrue(source.exists())

    def test_workspace_round_trip_uses_real_bundle_and_changed_root(self):
        self.workspace.example()
        old_path = self.root / "projects/Пример проекта"
        original = self.restored()
        original.write_text(json.dumps({"project_dir": str(old_path), "title": "Исходная история",
                                        "messages": [{"role": "user", "text": "Исходная цель"}]}))
        thread = next(t for t in self.workspace.project("Пример проекта")["threads"] if t["source"] == "restore")
        self.workspace.mutate("note", {"thread": thread["id"], "text": "Первое решение"})
        bundle = io.BytesIO()
        backup.write_bundle(backup.selection(self.root, ["Пример проекта"]), bundle)
        bundle.seek(0)
        with tempfile.TemporaryDirectory() as destination:
            backup.unpack(bundle, Path(destination))
            rebuilt = Workspace(destination)
            moved = rebuilt.project("Пример проекта")
            self.assertEqual(len(moved["tasks"]), 1)
            self.assertEqual({t["title"] for t in moved["threads"]}, {"Исходная история", "Рабочий журнал"})
            rebuilt.mutate("note", {"thread": thread["id"], "text": "Продолжили после переноса"})
            self.assertEqual([m["text"] for m in rebuilt.thread(thread["id"])["messages"]],
                             ["Исходная цель", "Первое решение", "Продолжили после переноса"])

    def test_traversal_and_links_cannot_expose_other_files(self):
        with self.assertRaises(ValueError):
            self.workspace.mutate("project", {"name": "../outside"})
        self.restored("Утраченный")
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "sensitive"
            outside.write_text('{"messages": [{"text": "secret"}]}')
            folder = self.root / ".agents/state/web-chat/threads"
            (folder / "link.json").symlink_to(outside)
            (self.root / "projects/link").symlink_to(other, target_is_directory=True)
            summary = self.workspace.summary()
            self.assertEqual(summary["skipped"], 1)
            self.assertNotIn("link", [p["id"] for p in summary["projects"]])
            self.assertEqual(len(self.workspace.project("@archive")["threads"]), 1)

    def test_explicit_agent_call_starts_once_and_uses_prior_history(self):
        self.workspace.example()
        tid = self.workspace.project("Пример проекта")["threads"][0]["id"]
        body = {"thread": tid, "agent": "sample", "text": "Продолжи",
                "request": "82bd33c8-4fd6-4cd5-913d-d8b96d040e0a"}
        with patch("hub.tools.ask", return_value="Сохранено") as ask, patch("hub.tools.catalog",
                return_value=[{"id": "sample", "available": True, "chat": True}]):
            self.workspace.mutate("ask", body)
            self.assertTrue(self.workspace.mutate("ask", body)["replayed"])
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(ask.call_args.args[1], self.root / "projects/Пример проекта")
        self.assertEqual([m["role"] for m in ask.call_args.args[3]], ["note"])
        self.assertEqual([m["role"] for m in self.workspace.thread(tid)["messages"]], ["note", "user", "assistant"])

    def test_http_rejects_external_host_origin_and_missing_token(self):
        with serve(self.root, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            port = server.server_port
            def call(method, path, headers=None, body=None):
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request(method, path, body, headers or {})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()
            self.assertEqual(call("GET", "/api/health"), (200, {"ok": True}))
            status, discipline = call("GET", "/api/discipline")
            self.assertEqual(status, 200)
            self.assertTrue(discipline["instructions"])
            self.assertTrue(all(s["title"] and s["text"] for s in discipline["sections"]))
            self.assertGreater(len(discipline["sections"]), 0)
            status, monitor = call("GET", "/api/monitor")
            self.assertEqual(status, 200)
            self.assertTrue({"running", "stalled", "done", "failed", "blocked"} <= set(monitor["counts"]))
            self.assertEqual(monitor["events"], [])
            self.assertEqual(call("GET", "/api/workspace", {"Host": "external.invalid"})[0], 403)
            token = call("GET", "/api/workspace")[1]["token"]
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-Hub-Token": token, "Content-Type": "application/json"}
            for changes in ({"Origin": "http://external.invalid"}, {"X-Hub-Token": ""}):
                self.assertEqual(call("POST", "/api/example", {**headers, **changes}, "{}")[0], 403)
            self.assertEqual(call("POST", "/api/example", headers, "{}")[0], 200)
            self.assertEqual(call("GET", "/api/project?id=..%2F")[0], 404)
            server.shutdown()

    def test_discipline_rejection_never_stores_or_sends_rejected_text(self):
        self.workspace.example()
        tid = self.workspace.project("Пример проекта")["threads"][0]["id"]
        body = {"thread": tid, "agent": "sample", "text": "synthetic-rejected",
                "request": "9a4c9967-fbbe-486e-afb8-39cfed2fb13b"}
        def check(text):
            if text == body["text"]:
                raise ValueError("Запрос остановлен")
        with patch("hub.discipline.check_text", side_effect=check), patch("hub.tools.ask") as ask:
            with self.assertRaises(ValueError):
                self.workspace.mutate("note", body)
            with patch("hub.tools.catalog", return_value=[{"id": "sample", "available": True, "chat": True}]):
                self.workspace.mutate("ask", body)
            ask.assert_not_called()
        history = self.workspace.thread(tid)["messages"]
        self.assertFalse(any(m["text"] == body["text"] for m in history))
        self.assertEqual(history[-1]["role"], "system")
