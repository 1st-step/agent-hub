"""Host-side selection for backup inspection and capture."""
import argparse
import json
import os
import tarfile
from pathlib import Path
import sys

from .backup import hub_sources, path_arg, permitted, require, restore, save, selection, valid_project_name


COMPONENTS = {"hub-dashboard": "dashboard", "session-watch": "session-watch",
              "ai-r": "ai-r", "agent-hub": "installer"}


def owner_hub(root):
    """Recognize the owner's direct link in the standard checkout layout."""
    home = Path.home()
    link, target = root / "hub", home / ".agents"
    if root != home / "dev/agents" or not link.is_symlink():
        return None
    if link.readlink() not in (target, Path("../../.agents")) or not target.is_dir():
        return None
    if any(path.lstat().st_uid != os.getuid() for path in (home, root.parent, root, link, target)):
        return None
    return path_arg(target)


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Перенос данных Agent Hub")
    parser.add_argument("action", nargs="?", default="plan", choices=["inspect", "plan", "save", "create", "restore"])
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument("--home", default=str(Path.home()))
    roots.add_argument("--agents-root", help="Корень с каталогами hub, dashboard, session-watch, ai-r и installer")
    parser.add_argument("--previous-root", action="append", default=[], metavar="PROJECT=PATH",
                        help="Привязать прежний абсолютный путь к выбранному проекту")
    parser.add_argument("--project", action="append", default=[])
    parser.add_argument("--exclude-list")
    parser.add_argument("--paths", action="store_true")
    parser.add_argument("--all-projects", action="store_true")
    parser.add_argument("--repo")
    parser.add_argument("--password-file")
    parser.add_argument("--snapshot")
    parser.add_argument("--target")
    args = parser.parse_args(argv)
    if args.action == "restore" and (args.agents_root is not None or args.previous_root):
        parser.error("Для восстановления укажите --target, --repo, --password-file и --snapshot")
    if args.action == "restore" and args.target:
        target = path_arg(args.target)
        home = Path.home()
        if target.is_relative_to(home / ".agents"):
            require(not owner_hub(home / "dev/agents"), "Для восстановления укажите пустой каталог вне дерева компонентов")
        require(not any(aggregate(parent) for parent in (target, *target.parents)),
                "Для восстановления укажите пустой каталог вне дерева компонентов")
    return args


def aggregate(path):
    return (path / "hub").is_dir() and (path.name == "agents" or
                                        any((path / component).is_dir() for component in COMPONENTS.values()))


def previous_paths(args):
    previous = {}
    for item in args.previous_root:
        key, sep, raw = item.partition("=")
        path = Path(raw)
        require(args.agents_root and sep and key in args.project and path.is_absolute()
                and ".." not in path.parts and str(path) == raw and raw != "/" and "\x00" not in raw,
                "Требуется выбранный компонент и его прежний абсолютный путь")
        root = path_arg(args.agents_root)
        if key != "hub" and path == Path.home() / ".agents":
            require(not owner_hub(root), "Прежний путь совпадает с другим компонентом")
        for owner, folder in {"hub": "hub", **COMPONENTS}.items():
            require(owner == key or path != root / folder,
                    "Прежний путь совпадает с другим компонентом")
        previous.setdefault("@hub" if key == "hub" else key, set()).add(path)
    if args.agents_root and "hub" in args.project:
        root = path_arg(args.agents_root)
        if owner_hub(root):
            previous.setdefault("@hub", set()).add(root / "hub")
    return previous


def component_sources(root, projects):
    require(root.is_dir() and projects, "Укажите существующий корень и хотя бы один --project")
    selected = set(projects)
    require(selected <= set(COMPONENTS) | {"hub"}, "Неизвестный компонент в --project")
    sources = {}
    for key in sorted(selected):
        if key == "hub":
            folder = owner_hub(root) or path_arg(root / "hub")
            require(folder.is_dir(), "Отсутствует каталог hub")
            hub = hub_sources(folder)
            require(hub, "Выбранный hub не содержит данных для переноса")
            sources.update(hub)
        else:
            folder = path_arg(root / COMPONENTS[key])
            require(folder.is_dir(), f"Отсутствует каталог для проекта {key}")
            sources["projects/" + key] = folder
    return sources


def legacy_sources(args):
    home = path_arg(args.home)
    projects = args.project
    directory = path_arg(home / "projects")
    available = {p.name for p in directory.iterdir() if valid_project_name(p.name) and p.is_dir()} if directory.is_dir() else set()
    require(not args.all_projects or directory.is_dir(), "--all-projects требует каталог projects/ выгрузки")
    require(not available or projects or args.all_projects, "Перечислите --project или выберите --all-projects")
    if args.all_projects:
        projects = sorted(set(projects) | available)
    if available - set(projects):
        print("Выбрана только часть проектов выгрузки", file=sys.stderr)
    sources = selection(home, projects)
    require(all(not aggregate(folder) for key, folder in sources.items() if key.startswith("projects/")),
            "Укажите --agents-root и выберите компоненты через --project")
    return sources


def reviewed_sources(args):
    if args.agents_root is not None:
        require(not args.all_projects, "Перечислите компоненты отдельными --project")
        sources = component_sources(path_arg(args.agents_root), args.project)
    else:
        sources = legacy_sources(args)
    omissions = []
    if args.exclude_list:
        omissions = json.loads(path_arg(args.exclude_list).read_text())
        require(isinstance(omissions, list) and all(isinstance(n, str) and permitted(n)
                and not any(c in n for c in "*?[]") for n in omissions) and len(set(omissions)) == len(omissions),
                "Требуется JSON-массив уникальных точных относительных путей")
    return sources, omissions, previous_paths(args)


def main(argv=None):
    os.umask(0o077)
    try:
        args = parse_args(argv)
        result = restore(args) if args.action == "restore" else save(args)
    except (OSError, ValueError, KeyError, tarfile.TarError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
