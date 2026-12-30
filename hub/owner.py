"""Install an owner's committed private dashboard into a managed local Incus guest."""
from __future__ import annotations

import ast
import hashlib
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile

DEST = "/opt/agent-hub-owner"
PANEL = re.compile(r"server/(?:hub_dashboard_server\.py|dashboard_ui/[A-Za-z0-9_]+\.py)\Z")
SOURCE = re.compile(r"scripts/(?:[A-Za-z_][A-Za-z0-9_]*/)*[A-Za-z_][A-Za-z0-9_]*\.py\Z")
ASSET = re.compile(r"/assets/[A-Za-z0-9_]+-[A-Za-z0-9_-]{6,}\.(?:css|js)\Z")
SECRET = re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{30,}|"
                    rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{32})")
MAX_FILE = 8 * 1024 * 1024
CONTRACT = ("AGENTS.md", "_docs/knowledge/harness-connection.md", "agent-configs/opencode/hub-v2/index.js",
            "lib/_agent_registry.json")
DEPENDENCIES = {
    "yaml": ("2aa43453b058dc322d84a20428441cca3e4ee6a3c000bfc6077217062c67a02c",
             "/usr/share/doc/python3-yaml/copyright", "f7dbbf7598bbd40e0ea8aabec5045466e45564463a75d35ce519e3ea75071f19"),
    "segno": ("5ed5db90a16ff486536ce271bd13425f5e48f880b475c2f9949cccfe7a582f32",
              "segno-1.6.6.dist-info/licenses/LICENSE", "de6c85fccf5d52902aa13dfe2dc6d2a2a106fc3419ed438f3460f0d4b76a6935"),
}


def _git(repo, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def _revision(repo):
    if repo.is_symlink() or repo.resolve() != repo or not repo.is_dir():
        raise ValueError("Укажите локальный каталог Git без символических ссылок.")
    if Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel")).strip()) != repo:
        raise ValueError("Укажите корень репозитория.")
    rev = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    files = {}
    for entry in _git(repo, "ls-tree", "-rz", rev).split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if mode in (b"100644", b"100755") and kind == b"blob":
                files[os.fsdecode(name)] = oid.decode()
    return rev, files


def _blob(repo, oid):
    if int(_git(repo, "cat-file", "-s", oid)) > MAX_FILE:
        raise ValueError("Слишком большой файл исходной версии.")
    return _git(repo, "cat-file", "blob", oid)


def _imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names]
            if isinstance(node, ast.ImportFrom):
                if node.module == "scripts":
                    pass
                elif node.module:
                    names = [node.module]
                elif node.level:
                    continue
            for n in names:
                yield n.removeprefix("scripts.").split(".")[0]


class AssetIndex(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = set()

    def handle_starttag(self, tag, attrs):
        if tag not in ("script", "link"):
            return
        path = dict(attrs).get("src" if tag == "script" else "href", "")
        if not ASSET.fullmatch(path):
            raise ValueError("В index.html разрешены только локальные файлы сборки /assets/.")
        self.assets.add(path[1:])


def _regular(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Требуется абсолютный путь без переходов в родительский каталог.")
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as error:
        raise ValueError("Файл сборки или зависимости отсутствует либо содержит ссылку.") from error
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
            raise ValueError("Недопустимый файл сборки.")
        data = f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ValueError("Слишком большой файл сборки.")
        return data


def _dist(repo):
    root = repo/"dist"
    page = _regular(root/"index.html")
    index = AssetIndex()
    index.feed(page.decode())
    if not any(f.endswith(".js") for f in index.assets):
        raise ValueError("В сборке отсутствует приложение.")
    return {**{"dashboard/dist/" + name: _regular(root/name) for name in index.assets},
            "dashboard/dist/index.html": page}


def _sources(hub, dashboard, hs, ds):
    files = {"dashboard/"+p: _blob(dashboard, oid) for p, oid in ds.items() if PANEL.fullmatch(p)}
    if "dashboard/server/hub_dashboard_server.py" not in files:
        raise ValueError("Отсутствует зафиксированный сервер панели.")
    by_module = {}
    for p in hs:
        if re.fullmatch(r"lib/(?:llm|llm_clients|llm_masking|api_rotation|resolve_consumer_route|agent_registry|agent_registry_constants)\.py", p):
            by_module.setdefault("lib", []).append(p)
        elif re.fullmatch(r"skills/session-summarizer/scripts/(?:audit_artifact\.py|session_summary_pkg/[a-z_]+\.py)", p):
            by_module.setdefault(p.split("/")[3].removesuffix(".py"), []).append(p)
        elif re.fullmatch(r"scripts/zcode-quota-watch/[A-Za-z_][A-Za-z0-9_]*\.py", p):
            by_module.setdefault(Path(p).stem, []).append(p)
        elif SOURCE.fullmatch(p):
            name = p.removeprefix("scripts/").split("/")[0].removesuffix(".py")
            by_module.setdefault(name, []).append(p)
    pending = {"project_updates", "build_hub_kanban", "hub_dashboard_data", "hub_core",
               "handoff_recovery_probe", "handoff_task_sources", "harness_profiles", "profile_image"}
    for data in files.values():
        pending.update(_imports(data))
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for path in by_module.get(name, []):
            data = _blob(hub, hs[path])
            files["home/.agents/"+path] = data
            pending.update(_imports(data))
    if "home/.agents/scripts/project_updates.py" not in files:
        raise ValueError("Отсутствуют зафиксированные модули хаба.")
    for path in CONTRACT:
        if path in hs:
            files["home/.agents/" + path] = _blob(hub, hs[path])
    for name in sorted(seen & DEPENDENCIES.keys()):
        files.update(_dependency(name))
    return files


def _dependency(name):
    digest, license_path, license_digest = DEPENDENCIES[name]
    for entry in sys.path:
        root = Path(entry) / name
        if not Path(entry).is_absolute() or not root.is_dir():
            continue
        files = {p.name: _regular(p) for p in sorted(root.glob("*.py"))}
        checksum = hashlib.sha256()
        for filename, data in files.items():
            checksum.update((filename + "\n").encode() + data)
        if checksum.hexdigest() != digest:
            continue
        license_file = Path(entry) / license_path
        if not license_file.is_file():
            continue
        license_data = _regular(license_file)
        if hashlib.sha256(license_data).hexdigest() == license_digest:
            files["LICENSE"] = license_data
            return {"vendor/" + name + "/" + n: data for n, data in files.items()}
    raise ValueError(f"Отсутствует проверенный пакет {name} с лицензией. См. docs/owner.md.")


def prepare(hub: Path, dashboard: Path):
    hub, dashboard = Path(hub).absolute(), Path(dashboard).absolute()
    hrev, hs = _revision(hub)
    drev, ds = _revision(dashboard)
    files = _sources(hub, dashboard, hs, ds)
    assets = _dist(dashboard)
    files.update(assets)
    for data in files.values():
        if SECRET.search(data):
            raise ValueError("Обнаружен возможный секрет. Импорт остановлен.")
    plan = {"hub": hrev, "dashboard": drev, "files": len(files),
            "assets_sha256": {n: hashlib.sha256(v).hexdigest() for n, v in assets.items()}}
    files["sources.json"] = json.dumps(plan, sort_keys=True).encode()
    files["serve.py"] = LAUNCH.encode()
    files["agent-hub-owner.service"] = UNIT.encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            t.addfile(info, io.BytesIO(data))
    return plan, raw.getvalue()


# Executed by the guest's dedicated process. All imported Python is in the
# root-owned tree, separate from projects and restored data.
LAUNCH = '''import os, pathlib, sys
from urllib.parse import urlsplit
base = pathlib.Path(__file__).resolve().parent
home = base / "home"
root = home / ".agents"
server = base / "dashboard/server"
os.environ.update(HOME=str(home), AGENTS_ROOT=str(root), HUB_DASHBOARD_DIST=str(base/"dashboard/dist"),
                  HUB_DASHBOARD_SERVER=str(server))
sys.path.insert(0, str(server))
sys.path.insert(0, str(base / "vendor"))
def readonly_process(event, args):
    if event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "socket.connect",
                 "os.remove", "os.rmdir", "os.rename", "os.symlink", "os.link", "os.chmod"):
        raise PermissionError("Private dashboard viewer")
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise PermissionError("Private dashboard viewer")
sys.addaudithook(readonly_process)
import hub_dashboard_server as app
port = int(sys.argv[1]) if len(sys.argv) == 2 else 8766
class ReadOnly(app.make_handler(root, port, None, None)):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/api/health", "/api/snapshot", "/api/monitor", "/api/chat/threads",
                    "/api/chat/messages", "/api/chat/history", "/api/chat/catalog", "/api/dashboard/tabs",
                    "/api/goals", "/api/projects") or path.startswith("/assets/"):
            return super().do_GET()
        self.send_error(403, "Owner viewer: route disabled")
    def do_POST(self):
        self.send_error(405, "Read-only owner dashboard")
    do_DELETE = do_PUT = do_PATCH = do_POST
    def log_message(self, *args):
        pass
app.HubHTTPServer(("127.0.0.1", port), ReadOnly).serve_forever()
'''

UNIT = '''[Unit]
Description=Agent Hub private dashboard (read-only)
After=local-fs.target
[Service]
User=hub
Group=hub
WorkingDirectory=/opt/agent-hub-owner
Environment=HOME=/opt/agent-hub-owner/home
Environment=PATH=/usr/bin:/bin
ExecStart=/usr/bin/python3 -IBS /opt/agent-hub-owner/serve.py
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
NoNewPrivileges=true
CapabilityBoundingSet=
UMask=0077
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
IPAddressDeny=any
IPAddressAllow=localhost
BindReadOnlyPaths=-/var/lib/agent-hub/.agents/state/web-chat:/opt/agent-hub-owner/home/.agents/state/web-chat
BindReadOnlyPaths=-/var/lib/agent-hub/.agents/_docs/tasks:/opt/agent-hub-owner/home/.agents/_docs/tasks
BindReadOnlyPaths=-/var/lib/agent-hub/projects:/opt/agent-hub-owner/home/dev
[Install]
WantedBy=multi-user.target
'''


def install(guest, hub: Path, dashboard: Path, dry_run=False):
    """Import local code into a fresh owner slot, leaving portable state intact."""
    plan, code = prepare(hub, dashboard)
    print(json.dumps(plan, ensure_ascii=False, indent=2), flush=True)
    if dry_run:
        return plan
    guest.check()
    # Refuse to overwrite a previous owner, unit or link. The target is under
    # root-owned /opt. Restored files are never extracted into this tree.
    guest.execute("sh", "-eu", "-c", r"""
        umask 022
        test ! -e /etc/systemd/system/agent-hub-owner.service
        test ! -L /etc/systemd/system/agent-hub-owner.service
        test ! -e /opt/agent-hub-owner
        test ! -L /opt/agent-hub-owner
        for src in /var/lib/agent-hub/.agents/state/web-chat /var/lib/agent-hub/.agents/_docs/tasks /var/lib/agent-hub/projects; do
            test "$(realpath -m -- "$src")" = "$src"
            test ! -e "$src" || test -d "$src"
        done
        mkdir -m 0755 /opt/agent-hub-owner
        unit=/etc/systemd/system/agent-hub-owner.service
        linked=
        rollback() {
            if test "$linked" = yes; then
                systemctl disable --now agent-hub-owner >/dev/null 2>&1 || :
                test ! -L "$unit" || unlink "$unit"
                systemctl daemon-reload || :
            fi
            rm -rf --one-file-system -- /opt/agent-hub-owner
        }
        trap rollback EXIT
        tar --no-same-owner -xf - -C /opt/agent-hub-owner
        mkdir -p /opt/agent-hub-owner/home/.agents/state/web-chat/threads /opt/agent-hub-owner/home/.agents/_docs/tasks /opt/agent-hub-owner/home/dev
        ln -s /opt/agent-hub-owner/agent-hub-owner.service "$unit"
        linked=yes
        systemctl daemon-reload
        systemctl enable --now agent-hub-owner
        /usr/bin/python3 -IBS -c '
import http.client, json, time
for retry in range(20):
    try:
        c = http.client.HTTPConnection("127.0.0.1", 8766, timeout=2)
        c.request("GET", "/api/health")
        r = c.getresponse()
        if r.status == 200 and json.loads(r.read()).get("ok") is True:
            break
    except (OSError, ValueError, http.client.HTTPException):
        pass
    time.sleep(0.5)
else:
    raise SystemExit("Панель владельца не ответила на /api/health. Установка отменена.")
'
        trap - EXIT
    """, user=False, input=code)
    guest.health(8766)
    return plan
