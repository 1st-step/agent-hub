"""Loopback web workspace for a portable Agent Hub installation."""
import argparse
import hashlib
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .backup import valid_project_name
from . import discipline


def safe(root, *parts):
    path = root.joinpath(*parts)
    if not path.is_relative_to(root) or any(part == ".." for part in path.parts):
        raise ValueError("Недопустимый путь.")
    for node in (path, *path.parents):
        if node == root.parent:
            break
        if node.is_symlink():
            raise ValueError("Символическая ссылка пропущена.")
    return path


def field(obj, key, limit=20000):
    text = obj.get(key)
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        raise ValueError(f"Проверьте поле {key}. Допустимо до {limit} символов.")
    return text.strip()


def name_of(text):
    if not valid_project_name(text):
        raise ValueError("В имени проекта допустимы буквы, цифры, пробелы, точки, дефисы и подчёркивания.")
    return text


def now():
    return datetime.now(timezone.utc).isoformat()


class Workspace:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if self.root != self.root.resolve():
            raise ValueError("Каталог данных должен быть обычным каталогом.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        for folder in ("projects", "portable"):
            safe(self.root, folder).mkdir(mode=0o700, exist_ok=True)
        self.thread_lock = threading.Lock()
        self.running = set()
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, project TEXT, text TEXT, done INTEGER);
                CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY, project TEXT, title TEXT);
                CREATE TABLE IF NOT EXISTS messages(thread TEXT, role TEXT, text TEXT, ts TEXT);
                CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, thread TEXT);
            """)

    @contextmanager
    def db(self):
        folder = safe(self.root, "portable")
        for suffix in ("", "-journal", "-wal", "-shm"):
            safe(folder, "workspace.sqlite3" + suffix)
        conn = sqlite3.connect(folder / "workspace.sqlite3", timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def imported(self):
        records, skipped = {}, 0
        try:
            directory = safe(self.root, ".agents", "state", "web-chat", "threads")
        except ValueError:
            return {}, 1
        for f in sorted(directory.glob("*.json")):
            try:
                path = safe(directory, f.name)
                if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
                    raise ValueError()
                data = json.loads(path.read_bytes())
                if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
                    raise ValueError()
                raw_path = data.get("project_dir")
                origin = Path(raw_path) if isinstance(raw_path, str) else Path()
                key = hashlib.sha256(str(origin).encode()).hexdigest() if origin.is_absolute() and ".." not in origin.parts else None
                tid = "r-" + hashlib.sha256(f.name.encode()).hexdigest()
                records[tid] = {"id": tid, "title": str(data.get("title") or "Сохранённый чат"),
                                "source": "restore", "project": key, "messages": data["messages"]}
            except (ValueError, OSError, RecursionError):
                skipped += 1
        return records, skipped

    def index(self):
        projects = {p.name: p for p in safe(self.root, "projects").iterdir()
                    if p.is_dir() and not p.is_symlink() and valid_project_name(p.name)}
        hub = safe(self.root, ".agents") if not (self.root / ".agents").is_symlink() else None
        if hub and hub.is_dir():
            projects["@hub"] = hub
        records, skipped = self.imported()
        try:
            links = safe(self.root, "portable", "project-origins.json")
            origins = json.loads(links.read_bytes()) if links.is_file() and links.stat().st_size < 4*1024*1024 else {}
            if not isinstance(origins, dict):
                raise ValueError()
        except (OSError, ValueError, RecursionError):
            skipped += 1
            origins = {}
        by_origin = {}
        for pid, folder in projects.items():
            hashes = origins.get(pid, [])
            hashes = hashes if isinstance(hashes, list) else []
            for key in [*hashes, hashlib.sha256(str(folder).encode()).hexdigest()]:
                if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key):
                    by_origin.setdefault(key, set()).add(pid)
        for t in records.values():
            candidates = by_origin.get(t["project"], set())
            t["project"] = next(iter(candidates)) if len(candidates) == 1 else "@archive"
        if any(t["project"] == "@archive" for t in records.values()):
            projects["@archive"] = None
        return projects, records, skipped

    @staticmethod
    def label(key):
        return {"@hub": "Хаб", "@archive": "Архив диалогов"}.get(key, key)

    def summary(self):
        from .tools import catalog
        projects, records, skipped = self.index()
        return {"projects": [{"id": k, "name": self.label(k)} for k in sorted(projects)],
                "restored": len(records), "skipped": skipped, "tools": catalog()}

    def project(self, pid):
        projects, records, skipped = self.index()
        if pid not in projects:
            raise KeyError()
        docs = {}
        if path := projects[pid]:
            for key in ("goals", "taskmap"):
                try:
                    f = safe(path, "_docs", "tasks", key + ".md")
                    if f.is_file() and f.stat().st_size <= 4 * 1024 * 1024:
                        docs[key] = f.read_text()
                    elif f.exists():
                        skipped += 1
                except (ValueError, OSError):
                    skipped += 1
        threads = [{k: t[k] for k in ("id", "title", "source")} for t in records.values() if t["project"] == pid]
        with self.db() as db:
            threads += [dict(r, source="local") for r in db.execute("SELECT id,title FROM threads WHERE project=? ORDER BY rowid", (pid,))]
            tasks = [dict(r) for r in db.execute("SELECT id,text,done FROM tasks WHERE project=? ORDER BY rowid", (pid,))]
        return {"id": pid, "name": self.label(pid), "tasks": tasks, "threads": threads, "docs": docs, "skipped": skipped}

    def thread(self, tid):
        with self.db() as db:
            row = db.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
            history = [dict(r) for r in db.execute("SELECT role,text,ts FROM messages WHERE thread=? ORDER BY rowid", (tid,))]
        if row:
            return dict(row, messages=history)
        _, records, _ = self.index()
        t = records[tid]
        original = [{"role": str(m.get("role") or "system"), "text": str(m.get("text") or m.get("content") or ""),
                     "ts": str(m.get("ts") or "")} for m in t["messages"] if isinstance(m, dict)]
        return {**t, "messages": original + history}

    def mutate(self, action, data):
        if action != "ask":
            for key in ("text", "name", "title"):
                if isinstance(data.get(key), str):
                    discipline.check_text(data[key])
        if action == "example":
            return self.example()
        if action == "project":
            pid = name_of(field(data, "name", 80))
            safe(self.root, "projects", pid).mkdir(mode=0o700)
            return {"id": pid}
        if action in ("note", "ask"):
            t = self.thread(field(data, "thread", 128))
            text = field(data, "text")
            if action == "ask":
                return self.ask(t, text, data)
            with self.thread_lock, self.db() as db:
                if t["id"] in self.running:
                    raise ValueError("Дождитесь ответа агента перед добавлением заметки.")
                db.execute("INSERT INTO messages VALUES(?,?,?,?)", (t["id"], "note", text, now()))
            return {"id": t["id"]}
        pid = field(data, "project", 255)
        self.project(pid)
        uid = uuid.uuid4().hex
        with self.db() as db:
            if action == "thread":
                db.execute("INSERT INTO threads VALUES(?,?,?)", (uid, pid, field(data, "title", 300)))
            elif action == "task":
                db.execute("INSERT INTO tasks VALUES(?,?,?,0)", (uid, pid, field(data, "text", 1000)))
            elif action == "complete" and isinstance(data.get("done"), bool):
                uid = field(data, "id", 64)
                if not db.execute("UPDATE tasks SET done=? WHERE project=? AND id=?", (data["done"], pid, uid)).rowcount:
                    raise KeyError()
            else:
                raise ValueError("Неизвестное действие.")
        return {"id": uid}

    def example(self):
        name = "Пример проекта"
        path = safe(self.root, "projects", name)
        path.mkdir(mode=0o700)
        task, tid = uuid.uuid4().hex, uuid.uuid4().hex
        try:
            with self.db() as db:
                db.execute("INSERT INTO tasks VALUES(?,?,?,0)", (task, name, "Проверить восстановление проекта"))
                db.execute("INSERT INTO threads VALUES(?,?,?)", (tid, name, "Рабочий журнал"))
                db.execute("INSERT INTO messages VALUES(?,?,?,?)",
                           (tid, "note", "Здесь сохраняются решения и вопросы по проекту.", now()))
        except sqlite3.Error:
            path.rmdir()
            raise
        return {"id": name}

    def ask(self, t, text, data):
        from . import tools
        request = str(uuid.UUID(field(data, "request", 50)))
        agent = field(data, "agent", 40)
        project = self.index()[0][t["project"]]
        if project is None:
            raise ValueError("Для вызова агента нужен восстановленный проект.")
        if not any(a["id"] == agent and a["available"] and a["chat"] for a in tools.catalog()):
            raise ValueError("Выберите доступного агента.")
        tid = t["id"]
        with self.thread_lock:
            with self.db() as db:
                prior = db.execute("SELECT thread FROM requests WHERE id=?", (request,)).fetchone()
                if prior and prior["thread"] == tid:
                    return {"id": tid, "replayed": True, "running": tid in self.running}
                if prior or tid in self.running:
                    raise ValueError("У этого диалога уже есть активный запрос.")
                db.execute("INSERT INTO requests VALUES(?,?)", (request, tid))
            self.running.add(tid)
        try:
            with discipline.run(self.root, request, agent, t["project"], text):
                discipline.check_text(text)
                history = self.thread(tid)["messages"]
                for message in history:
                    discipline.check_text(message["text"])
                with self.db() as db:
                    db.execute("INSERT INTO messages VALUES(?,?,?,?)", (tid, "user", text, now()))
                result = tools.ask(agent, project, text, history)
                discipline.check_text(result)
                with self.db() as db:
                    db.execute("INSERT INTO messages VALUES(?,?,?,?)", (tid, "assistant", result, now()))
            return {"id": tid}
        except (ValueError, RuntimeError) as exc:
            msg = str(exc)
            try:
                discipline.check_text(msg)
            except ValueError:
                msg = "Запуск остановлен. Подробности доступны в мониторинге."
            with self.db() as db:
                db.execute("INSERT INTO messages VALUES(?,?,?,?)", (tid, "system", msg, now()))
            return {"id": tid}
        finally:
            with self.thread_lock:
                self.running.discard(tid)


def serve(root, port):
    from .workspace_http import create_server
    return create_server(Workspace(root), port)


def main():
    parser = argparse.ArgumentParser(description="Панель переносимого хаба")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with serve(args.data, args.port) as server:
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
