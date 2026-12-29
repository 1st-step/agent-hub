import io
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hub import owner


def git(path, *args):
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", "-C", str(path), *args], stderr=subprocess.DEVNULL)


class OwnerInstall(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.work = Path(t.name)
        self.hub = self.make_repo("h", {
            "scripts/project_updates.py":"import used\n", "scripts/used.py":"VALUE=1\n",
            "scripts/unused.py":"VALUE='private'\n", "config/model.json":"personal", ".env":"secret",
        })
        self.panel = self.make_repo("d", {
            "server/hub_dashboard_server.py":"import project_updates\n",
            "server/dashboard_ui/loader.py":"import project_updates\n", "src/app.ts":"source",
        })
        self.dist = self.panel / "dist"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "assets/index-hash1234.js").write_text("console.log(1)")
        (self.dist / "index.html").write_text('<script type="module" src="/assets/index-hash1234.js"></script>')

    def make_repo(self, name, files):
        repo = self.work / name
        repo.mkdir()
        git(repo, "init", "-q")
        for path, data in files.items():
            f = repo/path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(data)
        git(repo, "add", ".")
        git(repo, "-c","user.name=Test","-c","user.email=user@example.invalid","commit","-qm","fixture")
        return repo

    def bundle(self):
        return owner.prepare(self.hub, self.panel)

    def test_only_imported_committed_code_and_built_assets(self):
        (self.hub / "scripts/used.py").write_text("DIRTY=1")
        (self.dist / ".env").write_text("unrelated")
        plan, data = self.bundle()
        with tarfile.open(fileobj=io.BytesIO(data)) as arc:
            names = arc.getnames()
            self.assertEqual(arc.extractfile("home/.agents/scripts/used.py").read(), b"VALUE=1\n")
            self.assertIn("dashboard/dist/assets/index-hash1234.js", names)
            self.assertFalse(any(n.endswith(("unused.py",".env","model.json")) for n in names))
        self.assertEqual(plan['hub'],git(self.hub,"rev-parse","HEAD").decode().strip())

    def test_symlink_build_and_remote_script_fail(self):
        asset = self.dist / "assets/index-hash1234.js"
        asset.unlink()
        asset.symlink_to(self.work / "private-key")
        with self.assertRaises(ValueError):
            self.bundle()
        asset.unlink()
        asset.write_text("1")
        (self.dist/"index.html").write_text('<script src="https://example.invalid/a.js"></script>')
        with self.assertRaises(ValueError):
            self.bundle()

    def test_dry_run_never_connects(self):
        result=owner.install(None,self.hub,self.panel,True)
        self.assertEqual(result['dashboard'],git(self.panel,"rev-parse","HEAD").decode().strip())

    def test_secrets_in_source_rejected(self):
        (self.hub/"scripts/used.py").write_text("CREDENTIAL='ghp_"+"x"*36+"'\n")
        git(self.hub,"add",".")
        git(self.hub,"-c","user.name=Test","-c","user.email=user@example.invalid","commit","-qm","fixture2")
        with self.assertRaises(ValueError):
            self.bundle()

    def test_unknown_dependency_content_rejected_without_import(self):
        vendor = self.work / "segno"
        vendor.mkdir()
        (vendor / "__init__.py").write_text("raise Exception('unexpected import')")
        with patch.object(owner.sys, "path", [str(self.work)]):
            with self.assertRaisesRegex(ValueError, "segno"):
                owner._dependency("segno")
