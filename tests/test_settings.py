import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hub import incus, main


class SettingsTest(unittest.TestCase):
    def interactive(self, answers):
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=answers), \
                patch("shutil.which", return_value="/usr/bin/incus"), patch.object(incus.Guest, "install") as install, \
                redirect_stdout(io.StringIO()) as screen:
            self.assertEqual(main.main([]), 0)
        return screen.getvalue(), install

    def test_default_install_is_offline(self):
        screen, install = self.interactive(["1", "", "", "д"])
        self.assertIn("2 ГиБ", screen)
        self.assertIn("default", screen)
        values = install.call_args.kwargs
        self.assertEqual((values["cpu"], values["memory"], values["online"]), (2, 2, False))
        self.assertIsNone(values["source"])

    def test_restore_customization_retries_and_preserves_path(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/"portable").mkdir()
            image = "local:" + "b"*64
            screen, install = self.interactive(["2", "agent-hub-alex", directory, "1", "0", "1", "3",
                                                 "2", "6", "3", "4", "fast", "5", image, "", "да"])
            self.assertIn("целое", screen)
            self.assertIn("6 ГиБ", screen)
            self.assertIn("fast", screen)
            install.assert_called_once_with(source=Path(directory), online=True, image=image,
                                            pool="fast", cpu=3, memory=6)

    def test_preview_cancel_and_decline_do_not_install(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            for answers in (["8", "", "2", "4", ""], ["1", "", "0"], ["1", "", "", ""]):
                screen, install = self.interactive(answers)
                self.assertIn("Настройки", screen)
                install.assert_not_called()

    def test_cli_checks_before_any_external_command(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")), \
                redirect_stdout(io.StringIO()) as screen:
            for flag, value in [("--cpu", "-1"), ("--memory", "0"), ("--cpu", "2.5"),
                                ("--memory", "inf"), ("--pool", "../x"), ("--image", "remote:foo")]:
                with self.subTest(flag=flag), self.assertRaises(ValueError):
                    main.main(["install", "--dry-run", flag, value])
            main.main(["install", "--dry-run", "--cpu", "3", "--memory", "4", "--pool", "ssd"])
            self.assertIn("CPU 3", screen.getvalue())
            self.assertIn("4 ГиБ", screen.getvalue())
            self.assertIn("ssd", screen.getvalue())

    def test_effective_init_arguments(self):
        guest = incus.Guest("agent-hub-test")
        for online, pool in ((False, None), (True, None), (True, "fast"), (False, "fast")):
            with self.subTest(online=online, pool=pool), patch.object(guest, "info", return_value=None), \
                    patch.object(guest, "provision"), patch.object(incus,"command") as command:
                guest.install(cpu=3, memory=4, online=online, pool=pool)
                args = command.call_args.args
                self.assertIn("limits.cpu=3", args)
                self.assertIn("limits.memory=4GiB", args)
                self.assertEqual("--no-profiles" in args, not online)
                if online and pool is None:
                    self.assertNotIn("-s", args)
                else:
                    self.assertEqual(args[args.index("-s")+1], pool or "default")

    def test_invalid_network_profile_explains_reserved_name(self):
        guest = incus.Guest("agent-hub-test")
        info = dict(type="container", config={"user.agent-hub": incus.MARK},
                    expanded_config={}, expanded_devices={"root": dict(type="disk", path="/", pool="default")})
        with patch.object(guest, "info", return_value=info), patch.object(incus, "command") as command:
            with self.assertRaisesRegex(ValueError, "agent-hub-test.*свободное имя"):
                guest.provision(None, None, True)
            command.assert_not_called()
