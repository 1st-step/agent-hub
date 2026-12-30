import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class LayoutTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "dev" / "agents"
        for part in ("hub", "dashboard", "ai-r", "installer", "session-watch"):
            folder = self.root / part
            folder.mkdir(parents=True)
            (folder / "README.md").write_text(part)
        tasks = self.root / "hub/_docs/tasks"
        tasks.mkdir(parents=True)
        (tasks / "taskmap.md").write_text("private tasks")

    def cli(self, *args, ok=True):
        p = subprocess.run([str(ROOT / "hubctl"), "backup", *map(str, args)],
                           capture_output=True, text=True, cwd=ROOT, env={**os.environ, "HOME": str(self.home)})
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        return p

    def test_owner_hub_link(self):
        link = self.root / "hub"
        actual = self.home / ".agents"
        link.rename(actual)
        link.symlink_to("../../.agents")
        args = ["--agents-root", self.root, "--project", "hub"]
        plan = self.cli("inspect", *args)
        self.assertEqual(set(plan["roots"]), {".agents/_docs/tasks/taskmap.md"})
        key = actual / "recovery.key"
        key.write_text("synthetic")
        key.chmod(0o600)
        repo = self.home / "repository"
        repo.mkdir()
        (repo / "config").touch()
        err = self.cli("save", *args, "--repo", repo, "--password-file", key, ok=False)
        self.assertIn("пересекаются", err.stderr)
        self.assertIn("вне дерева компонентов", self.cli("restore", "--target", actual / "new", ok=False).stderr)
        other = self.home / "elsewhere"
        actual.rename(other)
        actual.symlink_to(other)
        self.cli("inspect", *args, ok=False)
        actual.unlink()
        other.rename(actual)
        link.unlink()
        intermediate = self.home / "alias"
        intermediate.symlink_to(actual)
        link.symlink_to(intermediate)
        self.cli("inspect", *args, ok=False)
        link.unlink()
        link.symlink_to(self.root / "dashboard")
        self.cli("inspect", *args, ok=False)

    def test_select_named_component(self):
        plan = self.cli("inspect", "--agents-root", self.root, "--project", "hub-dashboard")
        self.assertEqual(set(plan["roots"]), {"projects/hub-dashboard"})
        self.assertEqual(plan["roots"]["projects/hub-dashboard"]["files"], 1)
        plan = self.cli("inspect", "--agents-root", self.root, "--project", "hub",
                        "--project", "ai-r", "--project", "agent-hub", "--project", "session-watch")
        self.assertEqual(set(plan["roots"]), {".agents/_docs/tasks/taskmap.md", "projects/ai-r",
                                               "projects/agent-hub", "projects/session-watch"})

    def test_refuses_unscoped_container_and_alias(self):
        self.cli("inspect", "--home", self.home, "--project", "agents", ok=False)
        for opts in ([], ["--all-projects"], ["--project", "agents"], ["--project", "../hub"],
                     ["--home", self.home, "--project", "hub"]):
            self.cli("inspect", "--agents-root", self.root, *opts, ok=False)
        folder = self.root / "dashboard"
        folder.rename(self.root / "real-dashboard")
        folder.symlink_to(self.root / "real-dashboard")
        self.cli("inspect", "--agents-root", self.root, "--project", "hub-dashboard", ok=False)

    @unittest.skipUnless(shutil.which("restic"), "restic unavailable")
    def test_restored_thread_keeps_project_after_move(self):
        from hub.workspace import Workspace
        previous = self.home / "earlier" / "hub-dashboard"
        actual = self.home / ".agents"
        link = self.root / "hub"
        link.rename(actual)
        link.symlink_to(actual)
        threads = link / "state/web-chat/threads"
        threads.mkdir(parents=True)
        for name, path in (("before", previous), ("current", self.root / "dashboard"),
                           ("physical", actual), ("linked", link)):
            (threads / (name + ".json")).write_text(json.dumps(
                {"project_dir": str(path), "title": name, "messages": [{"text": name}]}))
        (self.root / "dashboard/.git").write_text("ignored")
        project = ["--agents-root", self.root, "--project", "hub-dashboard", "--project", "hub"]
        key = self.home / "password"
        key.write_text("synthetic-test-password")
        key.chmod(0o600)
        repo = self.home / "repository"
        options = ["--repo", repo, "--password-file", key]
        subprocess.run(["restic", "--no-cache", "-r", repo, "--password-file", key, "init"],
                       check=True, capture_output=True)
        saved = self.cli("create", *project, *options, "--previous-root", "hub-dashboard=" + str(previous))
        self.root.rename(self.home / "unavailable")
        actual.rename(self.home / "offline")
        dest = self.home / "clean"
        self.cli("restore", *options, "--target", dest, "--snapshot", saved["snapshot"])
        self.assertEqual((dest / "projects/hub-dashboard/README.md").read_text(), "dashboard")
        self.assertFalse((dest / "projects/hub-dashboard/.git").exists())
        self.assertFalse((dest / "projects/ai-r").exists())
        self.assertEqual({t["title"] for t in Workspace(dest).project("hub-dashboard")["threads"]},
                         {"before", "current"})
        self.assertEqual({t["title"] for t in Workspace(dest).project("@hub")["threads"]},
                         {"physical", "linked"})

    def test_restore_destination_outside_component_tree(self):
        err = self.cli("restore", "--target", self.root / "hub/new", ok=False)
        self.assertIn("вне дерева компонентов", err.stderr)

    def test_overlap_and_ambiguous_historical_paths(self):
        args = ["--agents-root", self.root, "--project", "ai-r", "--project", "hub-dashboard"]
        for alias in ("ai-r=relative", "ai-r=/x/../y", "absent=/old", "hub-dashboard=" + str(self.root / "ai-r")):
            self.cli("inspect", *args, "--previous-root", alias, ok=False)
        self.cli("inspect", *args, "--previous-root", "ai-r=/old", "--previous-root", "hub-dashboard=/old", ok=False)
        key = self.root / "installer/password"
        key.write_text("fake")
        key.chmod(0o600)
        repo = self.home / "repository"
        repo.mkdir()
        (repo / "config").write_text("test")
        err = self.cli("save", *args, "--repo", repo, "--password-file", key, ok=False)
        self.assertIn("пересекаются", err.stderr)

    def test_denies_alias_of_unselected_project(self):
        for other in ("ai-r", "hub", "installer", "session-watch"):
            self.cli("inspect", "--agents-root", self.root, "--project", "hub-dashboard",
                     "--previous-root", "hub-dashboard=" + str(self.root / other), ok=False)
