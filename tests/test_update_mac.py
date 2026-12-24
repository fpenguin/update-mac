import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "lib/update-mac"
sys.path.insert(0, str(LIB))
import brew_fallback as fallback
import detect_app_updates as detector
import updater


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "Applications"
        self.path = self.root / "Bionic.app"
        self.bundle = "ai.elementlabs.bionic"
        self.write_app(self.path)
        env = patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/usr/bin:/bin",
                                       "UPDATE_MAC_APP_DIRS": str(self.root)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.app, = detector.discover_apps()

    def write_app(self, path, version="1.2.0+2"):
        contents = path / "Contents"
        contents.mkdir(parents=True, exist_ok=True)
        exe = contents / "MacOS" / "Example"
        exe.parent.mkdir(exist_ok=True)
        exe.touch(mode=0o755)
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleExecutable": "Example",
            "CFBundleIdentifier": self.bundle, "CFBundleShortVersionString": version,
            "CFBundleVersion": "99", "SUFeedURL": "https://example.invalid/feed",
        }))

    def test_installer(self):
        for _ in range(2):
            subprocess.run(["/bin/zsh", str(ROOT / "install.sh")], check=True)
        command = self.home / ".local/bin/update-mac"
        self.assertIn(updater.VERSION, subprocess.check_output([command, "--version"], text=True))
        self.assertEqual((self.home / ".zshrc").read_text().count("export PATH="), 1)
        self.assertEqual(subprocess.run([command, "--typo"], capture_output=True).returncode, 2)

    def test_running(self):
        path = Path("/Applications/LM Studio.app")
        self.assertTrue(fallback.running(path, "  /Applications/LM Studio.app/Contents/Helpers/worker"))
        self.assertFalse(fallback.running(path, "/tmp/LM Studio.app/Contents/MacOS/process"))

    def test_fallback(self):
        path = Path("/Applications/Bionic.app")
        app = replace(self.app, path=path)
        info = {"token": "lm-studio-bionic", "tap": "homebrew/cask", "version": "1.2.0,3",
                "artifacts": [{"app": ["Bionic.app"], "target": str(path)}], "sha256": "a" * 64}
        with patch("platform.machine", return_value="arm64"), patch.object(Path, "is_symlink", return_value=False):
            self.assertIsNone(fallback.replacement_guard(info, app, "1.2.0+3"))
            for changes in ({"tap": "other/tap"}, {"artifacts": [{"pkg": ["installer.pkg"]}]},
                            {"artifacts": [{"app": ["Bionic.app"], "target": "/tmp/Bionic.app"}]},
                            {"version": "1.2.0,4"}, {"version": "1.2.0.3"}, {"sha256": "no_check"},
                            {"depends_on": {"arch": [{"type": "intel", "bits": 64}]}},
                            {"caveats": "accept terms"}):
                with self.subTest(changes=changes):
                    self.assertTrue(fallback.replacement_guard({**info, **changes}, app, "1.2.0+3"))
            self.assertTrue(fallback.replacement_guard(info, replace(app, bundle_id="other"), "1.2.0+3"))

    def test_version_guard(self):
        for version in ["unknown", "1.2.0+1", "1.2.0+2", "1.3-beta", "2.0", "1.3-rc1"]:
            self.assertTrue(fallback.version_guard(self.app, version))
        app = replace(self.app, bundle_id="com.binarynights.ForkLift-3", version="3.5")
        self.assertIn("paid", fallback.version_guard(app, "4.0", True))
        self.assertLess(detector.compare_versions("1.0-beta1", "1.0"), 0)

    def test_sparkle(self):
        feed = """<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>
          <item><sparkle:channel>beta</sparkle:channel><sparkle:shortVersionString>1.9</sparkle:shortVersionString></item>
          <item><enclosure sparkle:version="100" sparkle:shortVersionString="1.2.0 (100)" /></item>
          <item><sparkle:shortVersionString>1.2</sparkle:shortVersionString>
          <sparkle:version>101</sparkle:version><enclosure /></item>
          <item><enclosure sparkle:version="12345"/></item>
        </channel></rss>"""
        with patch.object(detector, "fetch_text", return_value=feed):
            self.assertEqual(detector.detect_sparkle(replace(self.app, version="1.2")).latest, "1.2 build 101")
            self.assertIsNone(detector.detect_sparkle(replace(self.app, version="1.2", build="101")))

    def test_bad_feed(self):
        with patch.object(detector, "fetch_text", return_value="not XML"):
            self.assertEqual(detector.main(), 1)

    def test_store_identity(self):
        with patch.object(detector, "fetch_json", return_value={"results": [{"bundleId": "other", "version": "50"}]}):
            self.assertIsNone(detector.detect_app_store(replace(self.app, app_store_candidate=True), "us"))
        self.assertEqual(detector.country_code(), "us")

    def test_store_platform(self):
        app = replace(self.app, app_store_candidate=True, version="1.1")
        result = {"kind": "software", "bundleId": app.bundle_id, "version": "4.2"}
        with patch.object(detector, "fetch_json", return_value={"results": [result]}):
            self.assertIsNone(detector.detect_app_store(app, "us"))
            wrapper = replace(app, info_path=app.path / "Wrapper/Runner.app/Info.plist")
            self.assertEqual(detector.detect_app_store(wrapper, "us").latest, "4.2")
            result["version"] = "1.2"
            self.assertEqual(detector.detect_app_store(app, "us").latest, "1.2")

    def test_quiet_reports(self):
        runner = updater.Updater(True)
        runner.inventory()
        row = {"installed_path": str(self.path), "installed_version": self.app.version,
               "bundleidentifier_original": self.bundle, "auto_updatable": False,
               "newest_version": "1.3-beta"}
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            runner.process_entry("client", row)
            with patch.object(updater, "cask_info", return_value={"artifacts": [{"pkg": ["a.pkg"]}]}):
                runner.managed({"name": "adobe-acrobat-reader"})
            os.environ["UPDATE_MAC_IGNORE"] = "Other, bionic"
            runner.process_entry("client", dict(row, newest_version="1.3"))
            self.assertTrue(detector.ignored(self.app))
            self.assertEqual(out.getvalue(), "")
            self.assertFalse(runner.ai_prompt())

    def test_duplicate_subfolder(self):
        self.write_app(self.root / "Vendor/Other.app")
        runner = updater.Updater(False)
        runner.inventory()
        self.assertEqual(len(runner.duplicates), 2)
        self.assertEqual(runner.guard(self.app, "1.3"), "duplicate bundle")

    def test_failed_scan_or_invalid_list_never_updates(self):
        for value in [subprocess.CalledProcessError(1, "scan"), "{}", "[]", '{"apps":[null]}', "not json"]:
            runner = updater.Updater(False)
            with patch.object(updater, "find_client", return_value="client"), \
                 patch.object(updater, "run", side_effect=[value] if isinstance(value, Exception) else [None, value]) as run:
                runner.attempt("scan", runner.macupdater)
                self.assertTrue(runner.failed)
                self.assertFalse(any("update" in call.args for call in run.call_args_list))

    def test_update_verifies_disk(self):
        runner = updater.Updater(False)
        with patch.object(updater, "run"):
            with self.assertRaises(ValueError):
                runner.install(self.app, "1.3", "fake")
        with patch.object(updater, "run", side_effect=lambda *_: self.write_app(self.path, "1.3")):
            runner.install(self.app, "1.3", "fake")

    def test_channel_guard(self):
        runner = updater.Updater(False)
        dropbox = replace(self.app, bundle_id="com.getdropbox.dropbox")
        obsidian = replace(self.app, bundle_id="md.obsidian")
        self.assertIn("beta", runner.guard(dropbox, "284.3.5251"))
        self.assertIn("early access", runner.guard(obsidian, "1.16.1"))

    def test_preview_with_candidate(self):
        runner = updater.Updater(True)
        runner.inventory()
        row = {"installed_path": str(self.path), "installed_version": self.app.version,
               "bundleidentifier_original": self.bundle, "type": "app",
               "newest_version": "1.3", "auto_updatable": True}
        with patch.object(updater, "run", return_value="/sbin/launchd") as run:
            runner.process_entry("client", row)
            run.assert_called_once_with("/bin/ps", "-axww", "-o", "comm=", capture=True)
        self.assertFalse(runner.attempted)
        self.assertEqual(runner.ai_prompt(), "")

    def test_copy_enter(self):
        runner = updater.Updater(False)
        runner.inventory()
        runner.unresolved("Example", "1", "2", "MacUpdater", "running", self.path)
        runner.unresolved("Example", "1", "2", "Sparkle", path=self.path)
        with patch("sys.stdout", new_callable=io.StringIO) as out, \
             patch.object(out, "isatty", return_value=True), \
             patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value=""), patch("subprocess.run") as copy:
            runner.print_ai_prompt()
        prompt = copy.call_args.kwargs["input"]
        self.assertEqual(copy.call_args.args[0], ["/usr/bin/pbcopy"])
        self.assertIn("--- BEGIN AI PROMPT ---\n" + prompt + "\n--- END AI PROMPT ---", out.getvalue())
        self.assertIn("ChatGPT Plus: GPT-6.3 Astra - Medium reasoning", out.getvalue())
        self.assertIn("Claude Pro: Claude Opus 5.5 - Medium effort", out.getvalue())
        self.assertNotIn("Recommended models:", prompt)
        self.assertNotIn(str(self.path), prompt)
        self.assertEqual(prompt.count("Example"), 1)
        self.assertIn("MacUpdater: running", prompt)
        self.assertIn("Sparkle", prompt)

    def test_no_clipboard(self):
        runner = updater.Updater(False)
        runner.inventory()
        with patch("sys.stdout", new_callable=io.StringIO) as out, \
             patch("builtins.input", return_value="n") as ask, patch("subprocess.run") as copy:
            runner.print_ai_prompt()
            runner.unresolved("App", "1", "1", reason="current")
            self.assertFalse(runner.ai_prompt())
            runner.unresolved("App", "1", "2", reason="running", path=self.path)
            runner.prompt_mode = "off"
            runner.print_ai_prompt()
            self.assertEqual(out.getvalue(), "")
            runner.prompt_mode = "ask"
            runner.print_ai_prompt()
            ask.assert_not_called()
            with patch.object(out, "isatty", return_value=True), patch("sys.stdin.isatty", return_value=True):
                runner.print_ai_prompt()
            ask.assert_called_once()
            copy.assert_not_called()

    def test_clipboard_fallback(self):
        runner = updater.Updater(True, "copy")
        runner.inventory()
        runner.unresolved("Example\n\x1b[2J /Users/someone/private", "1", "2", "Sparkle", path=self.path)
        with patch("sys.stdout", new_callable=io.StringIO) as out, \
             patch("subprocess.run", side_effect=FileNotFoundError()) as copy:
            runner.print_ai_prompt()
        self.assertIn("Command-C", out.getvalue())
        prompt = copy.call_args.kwargs["input"]
        self.assertIn("Preview only", prompt)
        self.assertNotIn("someone", prompt)
        self.assertNotIn("\x1b", prompt)
        self.assertFalse(runner.failed)

    def test_partial_detector_failure(self):
        runner = updater.Updater(False)
        runner.inventory()
        found = detector.Update("Example: Pro", "1", "2", "Sparkle", "https://private", str(self.path))
        with patch.object(detector, "detect_sparkle", return_value=found), \
             patch.object(detector, "detect_electron", side_effect=ValueError("private-token-123")):
            runner.detect()
        self.assertTrue(runner.failed)
        self.assertIn("Example: Pro", runner.ai_prompt())
        self.assertIn("check license", runner.ai_prompt())
        self.assertNotIn("private", runner.ai_prompt())
        self.assertNotIn("private-token-123", runner.ai_prompt())

    def test_cask_and_failed_updates(self):
        runner = updater.Updater(False)
        runner.inventory()
        with patch.object(updater, "cask_info", return_value={"artifacts": [{"pkg": ["file.pkg"]}]}):
            runner.managed({"name": "example", "installed_versions": ["1"], "current_version": "2"})
        self.assertFalse(runner.ai_prompt())
        rows = [{"name": name, "outdated": 1, "installed_path": str(self.path), "installed_version": "1",
                 "newest_version": name, "auto_updatable": False} for name in ("First", "Second")]
        with patch.object(updater, "find_client", return_value="client"), \
             patch.object(updater, "run", return_value=json.dumps({"apps": rows})), \
             patch.object(runner, "process_entry", side_effect=ValueError("private log")):
            runner.macupdater()
        self.assertTrue(runner.failed)
        self.assertIn("First", runner.ai_prompt())
        self.assertIn("Second", runner.ai_prompt())
        self.assertNotIn("private log", runner.ai_prompt())

    def test_deleted_before_prompt(self):
        runner = updater.Updater(True, "copy")
        runner.inventory()
        runner.process_entry("client", {"installed_path": str(self.root / "Missing.app"),
                                        "auto_updatable": False, "newest_version": "2"})
        self.assertFalse(runner.ai_prompt())
        runner.unresolved("Bionic", self.app.version, "2", "MacUpdater", path=self.path)
        self.assertTrue(runner.ai_prompt())
        (self.path / "Contents/MacOS/Example").unlink()
        self.assertFalse(runner.ai_prompt())
        self.write_app(self.path, "2")
        self.assertFalse(runner.ai_prompt())
        self.path.rename(self.root / "Moved.app")
        with patch("subprocess.run") as copy:
            runner.print_ai_prompt()
            copy.assert_not_called()

    def test_package_receipts(self):
        self.bundle = "org.openvpn.client.app"
        self.write_app(self.path, "3.9.1")
        runner = updater.Updater(True)
        runner.inventory()
        runner.cask_issue({"name": "adobe-acrobat-reader", "current_version": "26.003.22210"}, "manual")
        self.assertFalse(runner.ai_prompt())
        runner.cask_issue({"name": "openvpn-connect", "current_version": "3.9.2,6318"}, "manual")
        self.assertIn("3.9.2", runner.ai_prompt())

    def test_libreoffice_build(self):
        office = replace(self.app, bundle_id="org.libreoffice.script")
        self.assertTrue(updater.matches_release(office, "26.8.4.1", "26.8.4"))
        self.assertFalse(updater.matches_release(office, "26.8.40.1", "26.8.4"))
        self.assertFalse(updater.matches_release(self.app, "26.8.4.1", "26.8.4"))

    def test_extension_and_active_updater(self):
        runner = updater.Updater(False)
        runner.inventory()
        row = dict(installed_path=str(self.path), installed_version=self.app.version,
                   bundleidentifier_original=self.bundle, newest_version="1.3",
                   auto_updatable=True, type="app", outdated=1)
        extension = str(self.path / "Contents/PlugIns/Test.appex/Contents/MacOS/Test")
        with patch.object(updater, "run", return_value=extension), patch.object(runner, "install") as install:
            runner.process_entry("client", row)
            install.assert_called_once_with(self.app, "1.3", "client", "update", "--quiet", str(self.path))
            self.assertEqual(runner.guard(self.app, "1.3"), "running")
        spark = str(self.path / "Contents/Frameworks/Sparkle.framework/Versions/B/Autoupdate")
        with patch.object(updater, "run", return_value=spark), patch.object(runner, "install") as install:
            runner.process_entry("client", row)
            install.assert_not_called()
        self.assertIn("status check only", runner.ai_prompt())
        self.assertIn("Sparkle updater active", runner.ai_prompt())

    def test_prompt_requires_complete_accounting(self):
        self.bundle = "example.other"
        self.write_app(self.root / "Other.app")
        runner = updater.Updater(False)
        runner.inventory()
        for app in runner.apps.values():
            runner.unresolved(app.name, app.version, "1.3", "MacUpdater", "running", app.path)
        prompt = runner.ai_prompt()
        self.assertIn("all 2 records", prompt)
        self.assertIn("continue with the others", prompt)
        self.assertIn("one row per record", prompt)
        self.assertIn("not attempted", prompt)

    def test_channel_holds(self):
        runner = updater.Updater(False)
        for bundle, current, offered in [
            ("org.madebypatrick.apps2samsung", "3.3.1", "3.3.3"),
            ("org.fastocr.mac", "1.8", "1.9"),
            ("com.lujjjh.LinearMouse", "0.14.0-beta.1", "0.14.0"),
            ("org.hola.hola2e", "4.4", "9.99"),
        ]:
            app = replace(self.app, bundle_id=bundle, version=current)
            runner.apps[self.path] = app
            self.assertTrue(runner.guard(app, offered, True))
            runner.unresolved(app.name, current, offered, path=self.path)
            self.assertFalse(runner.ai_items)
        self.assertIsNone(detector.channel_hold(replace(self.app, bundle_id="org.madebypatrick.apps2samsung"), "3.3.4"))

    def test_conflicting_offers(self):
        runner = updater.Updater(True)
        runner.inventory()
        runner.unresolved("Bionic", self.app.version, "1.5.1", "MacUpdater", path=self.path)
        self.assertIn(self.bundle, runner.ai_prompt())
        found = detector.Update("Bionic", self.app.version, "1.6", "Sparkle", "", str(self.path))
        with patch.object(detector, "detect_sparkle", return_value=found):
            runner.detect()
        self.assertIn("1.5.1 vs 1.6", runner.references[0])
        self.assertFalse(runner.ai_prompt())

    def test_numeric_sparkle_preview(self):
        feed = """<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>
          <item><title>2.0 Beta 1</title><enclosure sparkle:shortVersionString="2.0"/></item>
          <item><enclosure sparkle:shortVersionString="3.0" sparkle:version="300-rc1"/></item>
          <item><enclosure sparkle:shortVersionString="4.0" sparkle:channel="beta"/></item>
        </channel></rss>"""
        with patch.object(detector, "fetch_text", return_value=feed):
            self.assertIsNone(detector.detect_sparkle(self.app))

    def test_reference_only(self):
        runner = updater.Updater(True)
        runner.inventory()
        runner.catalog = {self.path: {"outdated": 0}}
        found = detector.Update("Bionic", self.app.version, "1.3", "Sparkle", "", str(self.path))
        with patch.object(detector, "detect_sparkle", return_value=found):
            runner.detect()
        self.assertTrue(runner.references)
        self.assertFalse(runner.ai_prompt())

    def test_import_ignored(self):
        runner = updater.Updater(True)
        prefs = plistlib.dumps({"IgnoreApps": [str(self.path)]})
        with patch.object(updater, "find_client", return_value="client"), patch("subprocess.check_output", return_value=prefs):
            runner.inventory()
        self.assertNotIn(self.path, runner.apps)
        self.assertIn(self.path, runner.excluded)

    def test_fake_workflow(self):
        # Run the installed logic with ONLY fake commands on PATH, even on a developer Mac.
        for program in ("brew", "mas", "macupdater_client", "softwareupdate", "open"):
            file = self.home / program
            file.write_text("""#!/bin/sh
echo "${0##*/} $*" >> "$HOME/log"
case "$1" in
  outdated) echo '{"casks":[]}' ;;
  list) echo '{"apps":[]}' ;;
  update) exit "${FAKE_EXIT:-0}" ;;
esac
""")
            file.chmod(0o755)
        env = dict(os.environ, PATH=str(self.home), UPDATE_MAC_DETECT_THIRD_PARTY="0",
                   UPDATE_MAC_OPEN_GUI_UPDATERS="1", UPDATE_MAC_MAS_ACCURATE="1")
        client = self.home / "macupdater_client"
        del env["UPDATE_MAC_APP_DIRS"]
        code = ("import updater; updater.discover_apps = lambda: []; updater.find_client = lambda: " + repr(str(client)) +
                "; raise SystemExit(updater.main())")
        command = [sys.executable, "-B", "-c", code]
        subprocess.run(command + ["--dry-run"], env=env, cwd=LIB, check=True)
        log = self.home / "log"
        self.assertEqual(log.read_text().splitlines(), [
            "brew outdated --formula", "brew outdated --cask --greedy --json=v2", "mas outdated",
            "macupdater_client scan --quiet",
            "macupdater_client list --json --quiet", "softwareupdate --list"])
        log.unlink()
        subprocess.run(command + ["--apps-only"], env=env, cwd=LIB, check=True)
        self.assertNotIn("softwareupdate", log.read_text())
        self.assertNotIn("upgrade --cask", log.read_text())
        self.assertIn("mas update --accurate", log.read_text())
        result = subprocess.run(command, env=dict(env, FAKE_EXIT="7"), cwd=LIB)
        self.assertEqual(result.returncode, 1)
        self.assertIn("softwareupdate -ia --verbose", log.read_text())
