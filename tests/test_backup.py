import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PortableBackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "source"
        self.home.mkdir()
        self.put(".agents/state/web-chat/threads/chat.json", '{"messages":[{"text":"hello"}]}')
        self.put(".agents/_docs/tasks/taskmap.md", "do first")
        self.put(".agents/portable/tasks.json", "[]")
        self.put("dev/demo/README.md", "continue here")
        self.put("dev/demo/.env.production", "private")
        self.put("dev/demo/.git/config", "private")
        self.put(".ssh/id_ed25519", "private")
        self.repo = self.base / "repo"
        self.password = self.base / "password"
        self.password.write_text(os.urandom(30).hex())
        self.password.chmod(0o600)

    def put(self, name, content):
        p = self.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return p

    def cli(self, *args, home=None, ok=True):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "hub.backup", *map(str, args), "--home", str(home or self.home)],
            cwd=ROOT, capture_output=True, text=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def restic(self, *args):
        return subprocess.check_output(["restic", "--no-cache", "-r", self.repo,
                                        "--password-file", self.password, *args], text=True)

    def options(self):
        return ["--repo", self.repo, "--password-file", self.password]

    def test_preview_no_repository_and_reject_links(self):
        plan = self.cli("--project", "demo")
        self.assertEqual(plan["files"], 4)
        self.assertFalse(self.repo.exists())
        self.cli("--project", "../demo", ok=False)
        (self.home / "dev/demo/link").symlink_to(self.password)
        self.cli("--project", "demo", ok=False)

    def test_unicode_names_and_forward_only_archive(self):
        from hub.backup import selection, unpack, write_bundle
        name = "Пример проекта"
        (self.home / "dev/demo").rename(self.home / "dev" / name)
        self.assertIn("projects/" + name, self.cli("--project", name)["sources"])
        for invalid in ("../x", "@hub", "x/../y", ".git", "node_modules", "token", "x.", "x "):
            self.cli("--project", invalid, ok=False)

        class Pipe(io.BytesIO):
            def seek(self, *args):
                raise OSError("no seek")

            def tell(self):
                raise OSError("no tell")

        stream = Pipe()
        saved = write_bundle(selection(self.home, [name]), stream)
        stage = self.base / "stage"
        stage.mkdir()
        self.assertEqual(unpack(io.BytesIO(stream.getvalue()), stage), saved["files"])
        self.assertEqual((stage / "projects" / name / "README.md").read_text(), "continue here")
        digest = hashlib.sha256(str(self.home / "dev" / name).encode()).hexdigest()
        mapping = json.loads((stage / "portable/project-origins.json").read_text())
        self.assertEqual(mapping[name], [digest])
        self.assertEqual(mapping["@hub"], [hashlib.sha256(str(self.home / ".agents").encode()).hexdigest()])
        second_stream = Pipe()
        write_bundle(selection(stage, [name]), second_stream)
        again = self.base / "again"
        again.mkdir()
        unpack(io.BytesIO(second_stream.getvalue()), again)
        self.assertIn(digest, json.loads((again / "portable/project-origins.json").read_text())[name])

    def test_inspect_and_review_exact_omissions(self):
        self.put("dev/demo/private.txt", "-----BEGIN " + "PRIVATE KEY-----")
        (self.home / "dev/demo/link").symlink_to(self.password)
        args = ["--project", "demo"]
        report = self.cli("inspect", *args)
        self.assertEqual(report["roots"]["projects/demo"]["blocked"], 2)
        self.assertNotIn("private.txt", json.dumps(report))
        detailed = self.cli("inspect", *args, "--paths")
        paths = detailed["blockers"]
        self.assertEqual(sorted(paths), ["projects/demo/link", "projects/demo/private.txt"])
        exclusions = self.base / "reviewed.json"
        exclusions.write_text(json.dumps(list(paths)))
        plan = self.cli("plan", *args, "--exclude-list", exclusions)
        self.assertEqual(plan["explicit_omissions"], 2)
        for invalid in ("projects/demo/*", "projects/demo/README.md", "../file"):
            exclusions.write_text(json.dumps([invalid]))
            self.cli("plan", *args, "--exclude-list", exclusions, ok=False)

    def test_exported_projects_require_explicit_selection(self):
        (self.home / "dev").rename(self.home / "projects")
        self.cli("plan", ok=False)
        self.assertEqual(self.cli("plan", "--all-projects")["files"], 4)

    def test_private_content_and_symbolic_parents(self):
        file = self.put("dev/demo/keys.txt", "-----BEGIN " + "PRIVATE KEY-----")
        self.cli("--project", "demo", ok=False)
        file.unlink()
        self.put("dev/demo/poetry.lock", "locked dependencies")
        self.assertEqual(self.cli("--project", "demo")["files"], 5)
        user = self.base / "alias"
        user.symlink_to(self.home)
        self.cli(home=user, ok=False)

    def test_malformed_archive_rejected_before_publication(self):
        from hub.backup import unpack
        for name in ("../outside", "/root", ".agents/state/web-chat/secret.pem", "unexpected"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w") as archive:
                    archive.addfile(tarfile.TarInfo(name))
                raw.seek(0)
                unpack(raw, self.base / "quarantine")
        self.assertFalse((self.base / "outside").exists())

    def test_password_and_roots_must_be_separate(self):
        self.password.chmod(0o644)
        self.cli("save", *self.options(), ok=False)
        self.password.chmod(0o600)
        self.cli("save", "--repo", self.home, "--password-file", self.password, ok=False)

    @unittest.skipUnless(shutil.which("restic"), "restic unavailable")
    def test_real_restore_resave_and_foreign_snapshot(self):
        self.restic("init")
        sid = self.cli("save", "--project", "demo", *self.options())["snapshot"]
        self.assertRegex(sid, r"^[0-9a-f]{64}$")
        dest = self.base / "clean"
        self.home.rename(self.base / "unavailable")
        restore = ["restore", *self.options(), "--snapshot", sid, "--target", dest]
        self.cli(*restore)
        self.assertEqual((dest / "projects/demo/README.md").read_text(), "continue here")
        self.assertTrue((dest / ".agents/state/web-chat/threads/chat.json").is_file())
        self.assertTrue((dest / "portable/tasks.json").is_file())
        self.assertFalse((dest / "projects/demo/.env.production").exists())
        self.assertFalse((dest / "projects/demo/.git").exists())
        self.cli(*restore, ok=False)
        second = self.cli("save", *self.options(), "--project", "demo", home=dest)
        self.assertEqual(second["files"], 4)
        self.restic("backup", str(self.password.parent / "clean/projects/demo/README.md"))
        snapshots = json.loads(self.restic("snapshots", "--json"))
        foreign = next(s["id"] for s in snapshots if not s.get("tags"))
        bad_dest = self.base / "foreign"
        self.cli("restore", *self.options(), "--snapshot", foreign, "--target", bad_dest, ok=False)
        self.assertFalse(bad_dest.exists())
