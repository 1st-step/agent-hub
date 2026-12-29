import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from hub import incus, main


def good():
    return dict(type="container", config={"user.agent-hub": "portable-v1"},
                expanded_config={}, expanded_devices={"root": {"type": "disk", "path": "/", "pool": "default"}})


class GuardTest(unittest.TestCase):
    def test_a_separate_managed_guest_only(self):
        for name in ("dev", "local:host", "agent-hub/../../root", "--all", "agent-hub-"):
            with self.assertRaises(ValueError):
                incus.Guest(name)
        incus.Guest("agent-hub")
        incus.Guest("agent-hub-trial-123")
        incus.validate(good())
        for g in (dict(good(), config={}), dict(good(), type="virtual-machine"),
                  dict(good(), expanded_config={"security.privileged": "true"}),
                  dict(good(), expanded_config={"raw.lxc": "example"})):
            with self.assertRaises(ValueError):
                incus.validate(g)

    def test_device_policy(self):
        for device in [dict(type="disk", path="/mnt"), dict(type="proxy"), dict(type="usb"),
                       dict(type="nic", network="lan")]:
            g = good()
            g["expanded_devices"]["extra"] = device
            with self.assertRaises(ValueError):
                incus.validate(g)
        g=good()
        g["expanded_devices"]["eth0"] = dict(type="nic", network="test")
        incus.validate(g, online=True)

    def test_no_contaminated_import(self):
        with tempfile.TemporaryDirectory() as f:
            root = Path(f)
            (root/"projects").mkdir()
            (root/"projects"/"demo").mkdir()
            (root/"projects"/"demo"/"hello").write_text("ok")
            self.assertTrue(incus.data_files(root))
            for path in ["etc", ".ssh", ".agents/scripts", "portable/.env", "projects/demo/.git/config"]:
                entry=root/path
                entry.parent.mkdir(exist_ok=True, parents=True)
                entry.touch()
                with self.assertRaises(ValueError, msg=path):
                    incus.data_files(root)
                entry.unlink()
            (root/"projects"/"x").symlink_to("/etc")
            with self.assertRaises(ValueError):
                incus.data_files(root)

    def test_plan_cannot_write(self):
        with patch("subprocess.run", side_effect=AssertionError("external call")), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main.main(["install","--dry-run"]), 0)
        self.assertIn("agent-hub",out.getvalue())

    def test_never_overwrite_existing(self):
        guest = incus.Guest("agent-hub")
        with patch.object(guest,"info",return_value=good()), patch("subprocess.run",side_effect=AssertionError("mutation")):
            with self.assertRaises(ValueError):
                guest.install()

    def test_requested_network_requires_network_device(self):
        with self.assertRaises(ValueError):
            incus.validate(good(), online=True)

    def test_operator_menu(self):
        for number, command in (("5", "monitor"), ("6", "demo"), ("7", "rules")):
            with patch("builtins.input", side_effect=[number, "", "demo"]), contextlib.redirect_stdout(io.StringIO()):
                args = main.wizard()
            self.assertEqual(args[:3], [command, "--name", "agent-hub"])
            if number == "7":
                self.assertEqual(args[3:], ["--project", "demo"])
