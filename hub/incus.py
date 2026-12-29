"""Drive only explicitly managed local Incus guests. No host bind mounts."""
import json
import re
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from . import backup

APP = "/opt/agent-hub"
DATA = "/var/lib/agent-hub"
IMAGE = "images:ubuntu/24.04"
MARK = "portable-v1"
FILES = ("__init__.py", "backup.py", "guest.py", "workspace.py", "workspace_http.py", "tools.py", "discipline.py",
         "web/index.html", "web/app.js", "web/style.css", "agent-hub.service")


def settings(cpu, memory, image, pool):
    for value in (cpu, memory):
        if not re.fullmatch(r"[1-9][0-9]*", str(value)):
            raise ValueError("Введите положительное целое число без единиц измерения.")
    if not re.fullmatch(r"(?:images:ubuntu/24\.04|(?:local:|images:)[0-9a-f]{64})", image):
        raise ValueError("Нужен образ Ubuntu 24.04 либо полный отпечаток доверенного образа.")
    if pool is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", pool):
        raise ValueError("Некорректное имя хранилища")
    return int(cpu), int(memory)


def validate(info, online=False):
    if info.get("type") != "container" or info["config"].get("user.agent-hub") != MARK:
        raise ValueError("Чужой экземпляр. Выберите другое имя.")
    for key, val in info["expanded_config"].items():
        if key.startswith(("raw.", "linux.kernel_modules")) or (
                key.startswith("security.") and val not in ("false", "0", "")):
            raise ValueError(f"Недопустимая настройка Incus: {key}")
    devices = info["expanded_devices"]
    for d in devices.values():
        if d.get("type") == "disk" and d.get("path") == "/" and d.get("pool") and not d.get("source"):
            continue
        if online and d.get("type") == "nic" and d.get("network"):
            continue
        if d.get("type") != "none":
            raise ValueError("Запрещено подключение каталога хоста или незапрошенного устройства")
    if online and not any(d.get("type") == "nic" for d in devices.values()):
        raise ValueError("В профиле Incus нет сетевого устройства. Проверьте сеть или выберите автономный режим.")
    if not any(d.get("type") == "disk" for d in devices.values()):
        raise ValueError("Нет корневого диска")


def data_files(root):
    root = backup.path_arg(root)
    projects = root / "projects"
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not (backup.permitted(name) or (path.is_dir() and name in
                ("projects", ".agents", ".agents/state", ".agents/_docs", ".agents/_docs/tasks"))):
            raise ValueError("Недопустимый объект в каталоге восстановления")
    names = [p.name for p in projects.iterdir()] if projects.exists() else []
    return backup.selection(root, names)


def command(*args, **kw):
    return subprocess.run(["incus", *args], check=True, **kw)


def runtime(out):
    with tarfile.open(fileobj=out, mode="w", dereference=True) as tar:
        for name in FILES:
            f = Path(__file__).parent / name
            if f.is_symlink() or not f.is_file() or f.resolve() != f:
                raise ValueError(f"Проверьте файл установки: {name}")
            tar.add(f, "hub/" + name, recursive=False)
    out.seek(0)


class Guest:
    def __init__(self, name):
        if not re.fullmatch(r"agent-hub(?:-[a-z0-9]+)*", name) or len(name) > 50:
            raise ValueError("Используйте agent-hub или agent-hub-имя (a-z, 0-9)")
        self.name = name
        self.target = "local:" + name

    def info(self):
        all_guests = json.loads(command("list", "local:", "--format=json", capture_output=True).stdout)
        return next((g for g in all_guests if g["name"] == self.name), None)

    def check(self, running=True):
        data = self.info()
        if not data:
            raise ValueError("Экземпляр не найден. Начните с install.")
        validate(data, data["config"].get("user.agent-hub-network") == "online")
        if running and data["status"] != "Running":
            raise ValueError("Песочница остановлена. Выполните start.")
        return data

    def execute(self, *args, user=True, interactive=False, **kw):
        mode = "interactive" if interactive else "non-interactive"
        prefix = ["runuser", "-u", "hub", "--", "env", f"HOME={DATA}",
                  f"PATH={DATA}/.local/bin:/usr/local/bin:/usr/bin:/bin"] if user else []
        working = DATA if interactive else APP if user else "/"
        return command("exec", self.target, "--mode", mode, "--cwd", working, "--", *prefix, *args, **kw)

    def python(self, *args, **kw):
        return self.execute("/usr/bin/python3", "-EBs", "-m", "hub.guest", *args, **kw)

    def install(self, *, source=None, online=False, image=IMAGE, pool=None, cpu=2, memory=2):
        cpu, memory = settings(cpu, memory, image, pool)
        if self.info():
            raise ValueError("Имя занято. Выберите другое или запустите doctor. Данные не менялись.")
        with tempfile.TemporaryFile() as app, tempfile.TemporaryFile() as bundle:
            runtime(app)
            if source:
                backup.write_bundle(data_files(source), bundle)
                bundle.seek(0)
            print("1/4 · Подготовка Ubuntu. Существующие экземпляры не изменяются.", flush=True)
            devices = [] if online else ["--no-profiles"]
            if pool or not online:
                devices.extend(["-s", pool or "default"])
            command("init", image, self.target, *devices, "-c", "user.agent-hub=" + MARK,
                    "-c", "user.agent-hub-network=" + ("online" if online else "offline"),
                    "-c", f"limits.memory={memory}GiB", "-c", f"limits.cpu={cpu}")
            self.provision(app, bundle if source else None, online)

    def provision(self, app, bundle, online):
        try:
            validate(self.info(), online)
        except ValueError as exc:
            raise ValueError(f"{exc} Экземпляр {self.name} создан и не запущен. "
                             "Для повторной установки выберите свободное имя.") from exc
        print("2/4 · Проверка изоляции и запуск экземпляра.", flush=True)
        command("start", self.target)
        self.wait_ready()
        self.execute("sh", "-ec", """
            . /etc/os-release
            [ "$ID:$VERSION_ID" = ubuntu:24.04 ]
            command -v python3 >/dev/null
            useradd -M -U -d /var/lib/agent-hub -s /bin/bash hub
            install -d -o hub -g hub -m 0700 /var/lib/agent-hub
            mkdir /opt/agent-hub
        """, user=False)
        self.execute("tar", "--no-same-owner", "-xf", "-", "-C", APP, stdin=app, user=False)
        print("3/4 · Установка службы и проверенных данных.", flush=True)
        if bundle:
            self.python("load", stdin=bundle)
        self.execute("install", "-m", "644", APP + "/hub/agent-hub.service",
                     "/etc/systemd/system/agent-hub.service", user=False)
        self.execute("systemctl", "enable", "--now", "agent-hub", user=False)
        print("4/4 · Проверка ответа панели.", flush=True)
        self.health()

    def wait_ready(self):
        for _ in range(60):
            try:
                self.execute("test", "-S", "/run/systemd/private", user=False, capture_output=True, timeout=5)
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                time.sleep(1)
        raise ValueError("Не удалось дождаться systemd в песочнице")

    def health(self, port=8765):
        for _ in range(15):
            try:
                reply = self.python("relay", str(port), input=b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n",
                                    capture_output=True, timeout=6).stdout
                if b" 200 " in reply.splitlines()[0] and json.loads(reply.split(b"\r\n\r\n", 1)[1]).get("ok") is True:
                    return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, IndexError, ValueError):
                pass
            time.sleep(1)
        raise ValueError("Нет ответа /api/health. Проверьте журнал службы внутри Incus.")

    def export(self, target):
        self.check()
        target = backup.path_arg(target)
        if target.exists() or not target.parent.is_dir():
            raise ValueError("Нужен новый каталог в существующей папке")
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp, tempfile.TemporaryFile() as archive:
            self.execute("systemctl", "stop", "agent-hub", user=False)
            try:
                self.python("dump", stdout=archive)
            finally:
                self.execute("systemctl", "start", "agent-hub", user=False)
            archive.seek(0)
            stage = Path(tmp) / "verified"
            stage.mkdir(mode=0o700)
            count = backup.unpack(archive, stage)
            stage.rename(target)
        return count
