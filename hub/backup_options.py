"""Host-side selection for backup inspection and capture."""
import json
import sys

from .backup import path_arg, permitted, require, selection, valid_project_name


def reviewed_sources(args):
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
    omissions = []
    if args.exclude_list:
        omissions = json.loads(path_arg(args.exclude_list).read_text())
        require(isinstance(omissions, list) and all(isinstance(n, str) and permitted(n)
                and not any(c in n for c in "*?[]") for n in omissions) and len(set(omissions)) == len(omissions),
                "Требуется JSON-массив уникальных точных относительных путей")
    return sources, omissions
