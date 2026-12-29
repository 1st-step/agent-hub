"""Install and operate an isolated Agent Hub from Linux."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import VERSION, backup, bridge, incus


def confirm(prompt):
    return input(prompt + " [д/Н] ").strip().lower() in ("да", "д", "yes", "y")


def pool_label(pool, online):
    return pool or ("из профиля Incus" if online else "default")


def configure(args, preview):
    cpu, memory, online, pool, image = 2, 2, False, None, incus.IMAGE
    while True:
        print(f"""
    Настройки новой песочницы
    1   Процессоры (CPU)     {cpu}
    2   Память               {memory} ГиБ
    3   Сеть                 {"включена" if online else "выключена"} · переключить
    4   Хранилище            {pool_label(pool, online)}
    5   Ubuntu 24.04         {image}
        Папки и ключи хоста не подключаются.
    0   Отменить
    """)
        choice = input("Enter — " + ("показать план" if preview else "перейти к подтверждению")
                       + " или номер настройки: ").strip()
        if choice == "0":
            return []
        if not choice:
            args.extend(["--cpu", str(cpu), "--memory", str(memory), "--image", image])
            if pool:
                args.extend(["--pool", pool])
            if online:
                args.append("--online")
            return [*args, "--dry-run" if preview else "--confirm"]
        if choice == "3":
            online = not online
            continue
        prompts = {"1": "Число процессоров", "2": "Объём памяти в ГиБ",
                   "4": "Имя пула Incus или - для автоматического выбора",
                   "5": "Образ Ubuntu 24.04 (local: или images: и 64 шестнадцатеричных символа SHA-256) или - для стандартного"}
        if choice not in prompts:
            print("Выберите номер настройки от 1 до 5.")
            continue
        value = input(prompts[choice] + " (Enter — оставить): ").strip()
        if not value:
            continue
        new_pool, new_image = pool, image
        if choice == "4":
            new_pool = None if value == "-" else value
        if choice == "5":
            new_image = incus.IMAGE if value == "-" else value
        try:
            cpu, memory = incus.settings(value if choice == "1" else cpu,
                                         value if choice == "2" else memory, new_image, new_pool)
            pool, image = new_pool, new_image
        except ValueError as exc:
            print(exc)


def wizard():
    print("""
    Agent Hub  ·  установка в Incus
    1   Новая песочница и настройки
    2   Восстановить из проверенного каталога
    3   Проверить существующую песочницу
    4   Открыть панель
    5   Посмотреть запуски и сбои
    6   Проверить обработчики на двух примерах
    7   Добавить правила в проект
    8   Настройки и план без установки
    0   Выйти
    """)
    selected = input("Что сделать? [1] ").strip() or "1"
    if selected == "0":
        return []
    if selected not in {"1", "2", "3", "4", "5", "6", "7", "8"}:
        raise ValueError("Выберите пункт от 0 до 8")
    name = input("Имя отдельной песочницы [agent-hub] ").strip() or "agent-hub"
    args = [{"3": "doctor", "4": "open", "5": "monitor", "6": "demo", "7": "rules"}.get(selected, "install"), "--name", name]
    if selected == "7":
        project = input("Название проекта в панели (существующие правила сохранятся): ").strip()
        if not project:
            raise ValueError("Выберите проект")
        args.extend(["--project", project])
    if selected == "2":
        source = input("Путь к результату backup restore (не указывайте весь домашний каталог): ").strip()
        if not source:
            raise ValueError("Укажите каталог восстановления")
        args.extend(["--from-dir", source])
    if selected in ("1", "2", "8"):
        return configure(args, selected == "8")
    return args


def parser():
    p = argparse.ArgumentParser(prog="hubctl", description="Agent Hub · команды хоста и изолированной среды")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="action", required=True)
    for action, help_text in (
            ("install","создать новую песочницу"), ("owner","подключить исходную панель владельца для чтения"),
            ("rules","добавить правила в выбранный проект"), ("monitor","показать журнал запусков"),
            ("demo","проверить разрешённый и заблокированный запуск"), ("doctor","проверить изоляцию, панель и инструменты"),
            ("start","запустить"), ("stop","остановить с сохранением данных"), ("shell","открыть терминал пользователя hub"),
            ("open","открыть локальную панель"), ("export","выгрузить данные в новый каталог при остановленной панели"),
            ("backup","зашифровать или восстановить данные на хосте, см. backup --help")):
        a = sub.add_parser(action, help=help_text)
        if action != "backup":
            a.add_argument("--name", default="agent-hub")
        if action == "install":
            a.add_argument("--from-dir", type=Path)
            a.add_argument("--online", action="store_true")
            a.add_argument("--dry-run", action="store_true")
            a.add_argument("--confirm", action="store_true")
            a.add_argument("--cpu", default=2, help="число процессоров (по умолчанию 2)")
            a.add_argument("--memory", default=2, metavar="GiB", help="память в целых ГиБ (по умолчанию 2)")
            a.add_argument("--pool", help="пул Incus (автономно default, с сетью из профиля)")
            a.add_argument("--image", default=incus.IMAGE)
        if action == "owner":
            a.add_argument("--hub", required=True, type=Path)
            a.add_argument("--dashboard", required=True, type=Path)
            a.add_argument("--dry-run", action="store_true")
        if action == "rules":
            a.add_argument("--project", required=True)
        if action == "open":
            a.add_argument("--owner", action="store_true")
            a.add_argument("--port", type=int, default=0)
            a.add_argument("--no-browser", action="store_true")
        if action == "export":
            a.add_argument("--target", required=True, type=Path)
    return p


def main(argv=None):
    os.umask(0o077)
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["backup"]:
        return backup.main(args[1:])
    if not args:
        if not sys.stdin.isatty():
            parser().print_help()
            return 0
        args = wizard()
        if not args:
            return 0
    a = parser().parse_args(args)
    g = incus.Guest(a.name)
    if a.action == "install":
        cpu, memory = incus.settings(a.cpu, a.memory, a.image, a.pool)
        print(f"Новый экземпляр {g.name} · {a.image} · CPU {cpu} · {memory} ГиБ памяти")
        print("Хранилище:", pool_label(a.pool, a.online))
        print("Сеть:", "включена, только для доверенного пользователя" if a.online else "выключена")
        print("Папки хоста и ключи не подключаются. Для получения образа хосту может понадобиться сеть.")
        if a.from_dir:
            print(json.dumps(backup.write_bundle(incus.data_files(a.from_dir)), ensure_ascii=False))
        if a.dry_run:
            return 0
        if not shutil.which("incus"):
            raise ValueError("Нужен настроенный Incus. См. README, раздел «Подготовка».")
        if a.confirm and not confirm("Создать новую песочницу с этими параметрами?"):
            return 0
        g.install(source=a.from_dir, online=a.online, image=a.image, pool=a.pool, cpu=cpu, memory=memory)
        print(f"Готово. Откройте ./hubctl open --name {g.name}")
    elif a.action == "doctor":
        info = g.check()
        print(g.name, info["status"], "сеть:", info["config"].get("user.agent-hub-network", "offline"))
        print("Образ:", info["config"].get("volatile.base_image", "—"), flush=True)
        root = next(d for d in info["expanded_devices"].values() if d.get("type") == "disk")
        limits = info["expanded_config"]
        print("CPU", limits.get("limits.cpu", "—"), "· память", limits.get("limits.memory", "—"),
              "· хранилище", root["pool"])
        g.health()
        print("Панель: HTTP 200 · изоляция проверена", flush=True)
        g.execute("/usr/bin/python3", "-EBs", "-m", "hub.tools")
    elif a.action == "open":
        if not 0 <= a.port <= 65535:
            raise ValueError("Проверьте порт")
        bridge.serve(g, a.port, a.no_browser, 8766 if a.owner else 8765)
    elif a.action == "owner":
        from . import owner
        owner.install(g, a.hub, a.dashboard, a.dry_run)
    elif a.action in ("rules", "monitor", "demo"):
        g.check()
        params = ["apply", a.project] if a.action == "rules" else [a.action]
        g.execute("/usr/bin/python3", "-EBs", "-m", "hub.discipline", *params)
    elif a.action == "shell":
        g.check()
        g.execute("/bin/bash", "--noprofile", "--norc", interactive=True)
    elif a.action == "export":
        print("Проверено и выгружено файлов:", g.export(a.target))
    else:
        info = g.check(running=False)
        if (a.action == "start") != (info["status"] == "Running"):
            incus.command(a.action, g.target)
        if a.action == "start":
            g.wait_ready()
            g.health()
    return 0


def entry():
    try:
        return main()
    except (OSError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        print(f"Не удалось завершить операцию. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(entry())
