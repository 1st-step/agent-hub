"""Transfer selected Agent Hub data to a local encrypted restic repository."""
import errno
from collections import Counter
from contextlib import contextmanager, nullcontext
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tarfile
import tempfile

HUB_PATHS = (
    "_docs/audit", "_docs/tasks/project-updates.jsonl", "_docs/tasks/ideas_inbox.jsonl",
    "_docs/tasks/notes.jsonl", "_docs/tasks/taskmap.md", "_docs/tasks/goals.md",
    "state/task-display-ids.json", "state/session-inbox", "state/session-inbox.orphaned",
    "state/session-audit", "state/web-chat",
)
PROJECT_NAME = re.compile(r"[\w][\w .-]{0,99}\Z")
IGNORE = {".git", ".envrc", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker",
          ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".venv", "__pycache__",
          "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
          "credentials", "credentials.json", "auth.json", "secrets.json", "secrets",
          ".codex", ".claude", ".gemini", ".config", ".terraform", ".direnv"}
SECRET = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|gh[pousr]_[a-zA-Z0-9]{30,}"
                    rb"|sk-(?:proj-|ant-)[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}")
TAG = "portable-agent-hub-v1"
PAYLOAD = TAG + ".tar"
MANIFEST = "MANIFEST.json"
ORIGINS = "portable/project-origins.json"
SAFE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def require(condition, message):
    if not condition:
        raise ValueError(message)


def path_arg(value):
    require(bool(value), "Требуется путь")
    path = Path(value).expanduser()
    require(".." not in path.parts, "Путь содержит переход к родителю")
    path = path.absolute()
    require(path.resolve(strict=False) == path, "Путь содержит символическую ссылку")
    return path


def excluded(name, *, project=False):
    n = name.casefold()
    return (n in IGNORE or n == ".env" or n.startswith((".env.", "id_rsa", "id_ed25519"))
            or n.endswith((".pem", ".key", ".p12", ".pfx", ".kdbx", ".token", ".pyc"))
            or (not project and n.endswith(".lock"))
            or n.startswith((".sops.", "secrets.", "credentials.", "service-account-"))
            or n in {"password", "passwd", "token", "tokens.json", "service-account.json",
                     "application_default_credentials.json", "kubeconfig", "htpasswd", ".htpasswd"})


def valid_project_name(name):
    return (isinstance(name, str) and bool(PROJECT_NAME.fullmatch(name))
            and not name.endswith((".", " ")) and not excluded(name, project=True))


def within(a, b):
    return a == b or b in a.parents


def disjoint(a, b):
    require(not within(a, b) and not within(b, a), "Вход, копия и назначение пересекаются")


def hub_sources(hub):
    sources = {}
    for rel in HUB_PATHS:
        path = path_arg(hub / rel)
        if path.exists():
            sources[".agents/" + rel] = path
    portable = path_arg(hub / "portable")
    if portable.exists():
        sources["portable"] = portable
    return sources


def selection(home, projects):
    require(home.is_dir(), "Укажите существующий корень данных")
    sources = hub_sources(home / ".agents")
    portable = path_arg(home / "portable")
    if portable.exists():
        require("portable" not in sources, "Найдены два каталога portable. Уточните корень данных")
        sources["portable"] = portable
    for name in sorted(set(projects)):
        require(valid_project_name(name), "Недопустимое имя проекта")
        candidates = [p for p in (path_arg(home / "projects" / name), path_arg(home / "dev" / name)) if p.is_dir()]
        require(len(candidates) == 1, f"Требуется один исходный каталог проекта {name}")
        sources["projects/" + name] = candidates[0]
    require(sources, "В выбранном корне нет данных хаба или отмеченных проектов")
    return sources


class Blocked(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__("Запись заблокирована (" + reason + "). Проверьте backup inspect")


class Reader:
    def __init__(self, file):
        self.file = file
        self.sha = hashlib.sha256()
        self.tail = b""

    def read(self, size):
        chunk = self.file.read(size)
        inspected = self.tail + chunk
        if SECRET.search(inspected):
            raise Blocked("secret_signature")
        self.tail = inspected[-128:]
        self.sha.update(chunk)
        return chunk


@contextmanager
def source_parent(path):
    fd = os.open("/", SAFE_FLAGS | os.O_DIRECTORY)
    try:
        for component in path.parent.parts[1:]:
            child = os.open(component, SAFE_FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def node(path, name, archive, manifest, skipped, parent_fd, review, blockers):
    requested = name in review
    try:
        if requested and stat.S_ISDIR(os.stat(path, dir_fd=parent_fd, follow_symlinks=False).st_mode):
            raise ValueError("Исключать целый каталог нельзя")
        read_node(path, name, None if requested else archive, manifest, skipped, parent_fd, review, blockers)
    except (Blocked, OSError) as exc:
        reason = exc.reason if isinstance(exc, Blocked) else (
            "symbolic_link" if exc.errno == errno.ELOOP else "read_error")
        if requested and reason in {"secret_signature", "symbolic_link", "special_or_hardlink"}:
            review.remove(name)
            skipped["explicit"] += 1
        elif blockers is not None:
            blockers[name] = reason
            skipped[reason] += 1
        else:
            raise
    else:
        require(not requested, "Путь из списка исключений больше не заблокирован")


def read_node(path, name, archive, manifest, skipped, parent_fd, review, blockers):
    if name == ORIGINS:
        return  # Derived below from selected projects and previously verified paths.
    if excluded(path.name, project=name.startswith("projects/")):
        skipped["excluded"] += 1
        return
    mode = os.stat(path, dir_fd=parent_fd, follow_symlinks=False).st_mode
    if stat.S_ISLNK(mode):
        raise Blocked("symbolic_link")
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise Blocked("special_or_hardlink")
    fd = os.open(path, SAFE_FLAGS, dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            children = sorted(os.listdir(fd))
            entry = tarfile.TarInfo(name)
            entry.type, entry.mode = tarfile.DIRTYPE, 0o700
            if archive:
                archive.addfile(entry)
            manifest[name] = "dir"
            for child in children:
                node(Path(child), f"{name}/{child}", archive, manifest, skipped, fd, review, blockers)
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Blocked("special_or_hardlink")
            with os.fdopen(fd, "rb", closefd=False) as source:
                reader = Reader(source)
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = info.st_size, 0o700 if info.st_mode & 0o100 else 0o600
                if archive:
                    archive.addfile(entry, reader)
                else:
                    while reader.read(1024 * 1024):
                        pass
                manifest[name] = reader.sha.hexdigest()
        after = os.fstat(fd)
        if (info.st_mtime_ns, info.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            manifest.pop(name, None)
            raise Blocked("changed")
    finally:
        os.close(fd)


def prior_origins(sources):
    directory = sources.get("portable")
    if directory is None:
        return {}
    path = path_arg(directory / "project-origins.json")
    if not path.exists():
        return {}
    with source_parent(path) as parent:
        fd = os.open(path.name, SAFE_FLAGS, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 4_000_000,
                    "Недопустимый файл привязок проектов")
            result = json.loads(stream.read(4_000_001))
    require(isinstance(result, dict), "Недопустимая карта проектов")
    return result


def project_origins(sources, previous=None):
    old = prior_origins(sources)
    locations = {}
    for name, source in sources.items():
        parts = PurePosixPath(name).parts
        if parts[0] == "projects":
            locations[parts[1]] = source
        elif parts[0] == ".agents":
            locations["@hub"] = source.parents[len(parts) - 2]
    origins = {}
    for key, path in locations.items():
        values = old.get(key, [])
        require(isinstance(values, list) and len(values) < 2048 and all(
            isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in values),
            "Повреждены сведения о прежнем каталоге проекта")
        origins[key] = sorted({*values, hashlib.sha256(str(path).encode()).hexdigest()})
    for key, paths in (previous or {}).items():
        require(key in origins, "Прежний путь относится к проекту вне выбранных данных")
        for path in paths:
            digest = hashlib.sha256(str(path).encode()).hexdigest()
            require(not any(isinstance(values, list) and digest in values
                            for other, values in {**old, **origins}.items() if other != key),
                    "Один прежний путь соответствует разным проектам")
            origins[key] = sorted({*origins[key], digest})
        require(len(origins[key]) < 2048, "Слишком много прежних путей")
    return json.dumps(origins, ensure_ascii=True).encode()


def record_bytes(archive, name, raw):
    header = tarfile.TarInfo(name)
    header.size, header.mode = len(raw), 0o600
    archive.addfile(header, BytesIO(raw))


def write_bundle(sources, dest=None, *, omissions=(), inspect=False, paths=False, previous=None):
    manifest, skipped = {}, Counter()
    review, roots, blockers = set(omissions), {}, {} if inspect else None
    origins = project_origins(sources, previous)
    with tarfile.open(fileobj=dest, mode="w|") if dest else nullcontext() as archive:
        for out, source in sources.items():
            root_counts = Counter()
            with source_parent(source) as fd:
                node(Path(source.name), out, archive, manifest, root_counts, fd, review, blockers)
            skipped.update(root_counts)
            if inspect:
                roots[out] = dict(root_counts, files=sum(v != "dir" and (k == out or k.startswith(out + "/"))
                                                        for k, v in manifest.items()),
                                  blocked=sum(k == out or k.startswith(out + "/") for k in blockers))
        require(not review, "Список исключений содержит ненайденный путь")
        if inspect:
            return {"roots": roots, **({"blockers": blockers} if paths else {})}
        if archive:
            record_bytes(archive, ORIGINS, origins)
            manifest[ORIGINS] = hashlib.sha256(origins).hexdigest()
            raw = json.dumps({"format": TAG, "entries": manifest}, ensure_ascii=True).encode()
            require(len(raw) <= 64 * 1024 * 1024, "Список файлов превышает лимит формата")
            record_bytes(archive, MANIFEST, raw)
    return {"sources": sorted(sources), "files": sum(v != "dir" and k != ORIGINS for k, v in manifest.items()),
            "explicit_omissions": skipped["explicit"], "omitted_entries": skipped["excluded"]}


def repository(args):
    repo, key = path_arg(args.repo), path_arg(args.password_file)
    require(repo.is_dir() and (repo / "config").is_file(), "Укажите инициализированный локальный репозиторий restic")
    disjoint(repo, key)
    i = key.stat()
    require(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid() and i.st_nlink == 1
            and stat.S_IMODE(i.st_mode) in (0o400, 0o600) and i.st_size, "Требуется личный файл пароля с правами 0400 или 0600")
    return repo, key


def restic(repo, key, args, stdin=None, stdout=None):
    argv = ["restic", "--no-cache", "-r", "local:" + str(repo), "--password-file", str(key), *args]
    env = {"PATH": os.defpath, "LC_ALL": "C", "HOME": str(Path.home())}
    proc = subprocess.run(argv, env=env, stdin=stdin or subprocess.DEVNULL, stdout=stdout or subprocess.PIPE,
                          stderr=subprocess.PIPE)
    require(proc.returncode == 0, f"restic {args[0]} завершился с кодом {proc.returncode}. Проверьте путь, пароль и место на носителе")
    return proc.stdout


def lookup(repo, key, snapshot):
    rows = json.loads(restic(repo, key, ["snapshots", "--json", snapshot]))
    require(len(rows) == 1 and rows[0].get("tags") == [TAG] and rows[0].get("paths") == ["/" + PAYLOAD],
            "Снимок имеет другое назначение")
    result = rows[0]["id"]
    require(re.fullmatch(r"[a-f0-9]{64}", result) and result.startswith(snapshot), "Идентификатор снимка изменился")
    return result


def save(args):
    from .backup_options import owner_hub, reviewed_sources
    sources, omissions, previous = reviewed_sources(args)
    if args.action == "inspect":
        return write_bundle(sources, omissions=omissions, inspect=True, paths=args.paths, previous=previous)
    if args.action == "plan":
        return write_bundle(sources, omissions=omissions, previous=previous)
    repo, key = repository(args)
    boundaries = list(sources.values())
    if args.agents_root:
        root = path_arg(args.agents_root)
        boundaries.append(root)
        linked = owner_hub(root)
        if linked:
            boundaries.append(linked)
    for source in boundaries:
        disjoint(source, repo)
        disjoint(source, key)
    with tempfile.TemporaryFile() as buf:
        summary = write_bundle(sources, buf, omissions=omissions, previous=previous)
        buf.seek(0)
        lines = restic(repo, key, ["backup", "--json", "--stdin", "--stdin-filename", PAYLOAD,
                                   "--tag", TAG], stdin=buf).splitlines()
    snapshot = next((e["snapshot_id"] for e in map(json.loads, lines) if e.get("message_type") == "summary"), None)
    require(snapshot and re.fullmatch(r"[a-f0-9]{8,64}", snapshot), "Не получена квитанция restic")
    return {**summary, "snapshot": lookup(repo, key, snapshot)}


def permitted(name):
    parts = PurePosixPath(name).parts
    if not parts or "/".join(parts) != name or ".." in parts or any(excluded(p, project=parts[0] == "projects") for p in parts):
        return False
    if parts[0] == "portable":
        return True
    if parts[0] == "projects":
        return len(parts) >= 2 and valid_project_name(parts[1])
    return any(name == ".agents/" + root or name.startswith(".agents/" + root + "/") for root in HUB_PATHS)


def unpack(source, stage):
    entries, manifest = {}, None
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for member in archive:
            name = member.name
            if name == MANIFEST:
                require(member.isreg() and member.size <= 64 * 1024 * 1024 and manifest is None, "Некорректный список файлов")
                manifest = json.load(archive.extractfile(member))
                continue
            require(manifest is None and permitted(name) and name not in entries and not name.startswith("/"),
                    "Недопустимый путь или порядок в снимке")
            target = stage / name
            if member.isdir():
                target.mkdir(parents=True)
                entries[name] = "dir"
            else:
                require(member.isreg(), "В снимке есть ссылка или специальный файл")
                target.parent.mkdir(parents=True, exist_ok=True)
                reader = Reader(archive.extractfile(member))
                with target.open("xb") as out:
                    while chunk := reader.read(1024 * 1024):
                        out.write(chunk)
                target.chmod(0o700 if member.mode & 0o100 else 0o600)
                entries[name] = reader.sha.hexdigest()
    require(manifest == {"format": TAG, "entries": entries} and entries, "Содержимое не совпадает со списком файлов снимка")
    return sum(v != "dir" and k != ORIGINS for k, v in entries.items())


def restore(args):
    repo, key = repository(args)
    require(args.snapshot and re.fullmatch(r"[a-f0-9]{64}", args.snapshot), "Для восстановления требуется полный ID снимка")
    target = path_arg(args.target)
    for path in (repo, key):
        disjoint(path, target)
    require(target.parent.is_dir() and (not target.exists() or target.is_dir() and not any(target.iterdir())),
            "Требуется пустой каталог назначения с существующим родителем")
    snapshot = lookup(repo, key, args.snapshot)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp, "verified")
        stage.mkdir(mode=0o700)
        with tempfile.TemporaryFile() as archive:
            restic(repo, key, ["dump", snapshot, "/" + PAYLOAD], stdout=archive)
            archive.seek(0)
            files = unpack(archive, stage)
        stage.rename(target)
    return {"target": str(target), "files": files, "snapshot": snapshot}


def main(argv=None):
    from .backup_options import main as run
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
