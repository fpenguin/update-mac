"""Run independent update passes; a broken scan must never authorize an update."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from brew_fallback import (
    MAPPINGS, cask_target, cask_version, numeric, replacement_guard, running, version_guard,
)
from detect_app_updates import discover_apps, read_plist

VERSION = "1.0.0"
ERRORS = (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, IndexError, AttributeError)


def enabled(name, default="0"):
    return os.getenv("UPDATE_MAC_" + name, default) == "1"


def run(*args, capture=False):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout


def find_client():
    for root in (Path("/Applications"), Path.home() / "Applications"):
        client = root / "MacUpdater.app/Contents/Resources/macupdater_client"
        if client.is_file() and os.access(client, os.X_OK):
            return str(client)
    return shutil.which("macupdater_client")


def records(raw, key):
    items = json.loads(raw)[key]
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("invalid " + key + " response")
    return items


def cask_info(token):
    if not token or token.startswith("-") or any(ch.isspace() for ch in token):
        raise ValueError("invalid cask token")
    info, = records(run("brew", "info", "--cask", "--json=v2", token, capture=True), "casks")
    if info["token"] != token.split("/")[-1]:
        raise ValueError("unexpected cask")
    return info


class Updater:
    def __init__(self, preview):
        self.preview = preview
        self.failed = False
        self.apps = {}
        self.duplicates = set()
        self.attempted = set()
        self.brew_ready = False

    def attempt(self, label, action, *args):
        try:
            return action(*args)
        except ERRORS as exc:
            self.failed = True
            print(f"Failed: {label}: {exc}", file=sys.stderr, flush=True)

    def inventory(self):
        self.apps.clear()
        self.duplicates.clear()
        by_id = defaultdict(list)
        for app in discover_apps():
            self.apps[app.path] = app
            if app.bundle_id:
                by_id[app.bundle_id].append(app)
        for bundle, copies in by_id.items():
            if len(copies) > 1:
                for app in copies:
                    self.duplicates.add(app.path)
                    print(f"Duplicate: {bundle} {app.version} at {app.path}")

    def guard(self, app, latest, client=False):
        if app.bundle_id == "com.getdropbox.dropbox" and latest.split(".")[1:2] == ["3"]:
            return "possible Dropbox beta; check stable release"
        if app.bundle_id == "md.obsidian":
            return "check in-app updater; may require early access"
        if app.path in self.duplicates:
            return "duplicate bundle"
        if app.path in self.attempted:
            return "already attempted"
        if app.path.is_symlink() or app.app_store_candidate or not app.bundle_id:
            return "linked, App Store or unidentified app"
        reason = version_guard(app, latest, client and enabled("FORCE_MAJOR"))
        if reason:
            return reason
        if not (client and enabled("FORCE_QUIT")):
            processes = run("/bin/ps", "-axww", "-o", "comm=", capture=True)
            if not processes.strip():
                raise ValueError("empty process list")
            if running(app.path, processes):
                return "running"
        return None

    def install(self, app, latest, *args):
        label = f"{app.name}: {app.version} -> {latest}"
        if self.preview:
            print(f"Would update: {label} via {Path(args[0]).name}")
            return
        before = read_plist(app.info_path)
        version = str(before.get("CFBundleShortVersionString") or before.get("CFBundleVersion"))
        if (app.path.is_symlink() or before.get("CFBundleIdentifier") != app.bundle_id
                or version != app.version):
            raise ValueError("installation changed since inventory; scan again")
        self.attempted.add(app.path)
        run(*args)
        plist = read_plist(app.info_path)
        actual = str(plist.get("CFBundleShortVersionString") or plist.get("CFBundleVersion"))
        if plist.get("CFBundleIdentifier") != app.bundle_id or numeric(actual) != numeric(latest):
            raise ValueError(f"expected {latest}, found {actual}; verify installation")
        print(f"Updated: {label}")

    def managed(self, token):
        info = cask_info(token)
        path = cask_target(info)
        if path is None:
            print(f"Manual: {token}: package, complex installer or unverified target")
            return
        app = self.apps.get(path)
        if not app or not info.get("installed"):
            print(f"Skipped: {token}: no verified installation at {path}")
            return
        latest = cask_version(info, app)
        reason = self.guard(app, latest)
        if reason:
            print(f"Skipped: {token} ({reason})")
            return
        self.install(app, latest, "brew", "upgrade", "--cask", "--greedy", "--no-ask", token)

    def brew(self):
        if not shutil.which("brew"):
            print("Skipped: Homebrew not installed")
            return
        if self.preview:
            print("Preview uses available Homebrew metadata; no refresh or cleanup.")
            self.attempt("formula scan", run, "brew", "outdated", "--formula")
        else:
            run("brew", "update")
            self.attempt("formula upgrades", run, "brew", "upgrade", "--formula", "--no-ask")
        casks = records(run("brew", "outdated", "--cask", "--greedy", "--json=v2", capture=True), "casks")
        self.brew_ready = True
        if not casks:
            print("Homebrew casks: current")
        for item in casks:
            token = item["name"]
            if item.get("pinned"):
                print(f"Skipped: {token} (pinned)")
            else:
                self.attempt(token, self.managed, token)
        if not self.preview:
            run("brew", "cleanup")

    def store(self):
        if not shutil.which("mas"):
            if self.preview or not shutil.which("brew"):
                print("Skipped: mas not installed")
                return
            run("brew", "install", "--no-ask", "mas")
        if self.preview:
            # --accurate can initiate downloads even with 'outdated'.
            run("mas", "outdated")
        else:
            run("mas", "update", *(["--accurate"] if enabled("MAS_ACCURATE") else []))

    def process_entry(self, client, row):
        path = Path(row["installed_path"])
        auto = row["auto_updatable"]
        latest = row["newest_version"]
        if not isinstance(auto, bool) or not isinstance(latest, str) or not latest:
            raise ValueError("invalid update metadata")
        app = self.apps.get(path)
        if not app or not path.is_dir():
            print(f"Skipped: {path} (missing or outside inventory)")
            return
        label = f"{app.name}: {app.version} -> {latest}"
        if row["installed_version"] != app.version or row.get("bundleidentifier_original") != app.bundle_id:
            print(f"Manual: {label} (stale scan or identity mismatch)")
            return
        reason = self.guard(app, latest, auto)
        if reason:
            print(f"Skipped: {label} ({reason})")
        elif auto and row.get("type") == "app":
            flags = ["--quiet"]
            if enabled("FORCE_QUIT"):
                flags.append("--force-quit-running-apps")
            if enabled("FORCE_MAJOR"):
                flags.append("--force-major-version-update")
            self.install(app, latest, client, "update", *flags, str(path))
        elif (not auto and row.get("type") == "app" and enabled("REPLACE_WITH_HOMEBREW")
              and path.stem in MAPPINGS and self.brew_ready):
            token = MAPPINGS[path.stem][0]
            reason = replacement_guard(cask_info("homebrew/cask/" + token), app, latest)
            if reason:
                print(f"Manual: {label} ({reason})")
            else:
                self.install(app, latest, "brew", "install", "--cask", "--force", "--no-ask",
                             "homebrew/cask/" + token)
        else:
            print(f"Manual: {label} (check stable channel in original updater)")

    def macupdater(self):
        client = find_client()
        if not client and enabled("INSTALL_MACUPDATER") and not self.preview:
            run("brew", "install", "--cask", "--no-ask", "macupdater")
            client = find_client()
            if not client:
                raise ValueError("MacUpdater CLI unavailable after installation")
        if not client:
            print("Skipped: optional MacUpdater CLI not found")
            return
        scan = (client, "scan", "--outdated", "--quiet")
        run(*scan)
        rows = records(run(client, "list", "--hide-uptodate-apps", "--json", "--quiet",
                           capture=True), "apps")
        if not rows:
            print("MacUpdater: no outdated apps reported")
        before = len(self.attempted)
        for row in rows:
            self.attempt(row.get("name", "MacUpdater entry"), self.process_entry, client, row)
        if len(self.attempted) > before:
            run(*scan)

    def detect(self):
        if enabled("DETECT_THIRD_PARTY", "1"):
            detector = os.getenv("UPDATE_MAC_DETECTOR_PATH", str(Path(__file__).with_name("detect_app_updates.py")))
            run(sys.executable, "-EB", detector)
        else:
            print("Metadata detection disabled")

    def execute(self, skip_macos):
        if self.preview:
            print("Preview only: no installations or upgrades.", flush=True)
            os.environ["HOMEBREW_NO_AUTO_UPDATE"] = "1"
        for name, action in [("Inventory", self.inventory), ("Homebrew", self.brew),
                             ("Mac App Store", self.store), ("MacUpdater", self.macupdater),
                             ("Third-party update detection", self.detect)]:
            print(f"\n== {name} ==", flush=True)
            self.attempt(name, action)
        if not skip_macos:
            print("\n== macOS: " + ("list available updates" if self.preview else
                  "install all available updates (softwareupdate -ia --verbose)") + " ==", flush=True)
            if self.preview:
                self.attempt("macOS scan", run, "softwareupdate", "--list")
            else:
                self.attempt("macOS updates", run, "softwareupdate", "-ia", "--verbose")
        if not self.preview and enabled("OPEN_GUI_UPDATERS"):
            for name in ("Mole", "Pearcleaner", "MacUpdater"):
                self.attempt(name, run, "open", "-a", name)
        print("\nCompleted with failures." if self.failed else "\nDone.")
        return int(self.failed)


def main():
    parser = argparse.ArgumentParser(prog="update-mac", description="Update apps and, by default, macOS.")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    parser.add_argument("--dry-run", "--preview", action="store_true", help="scan without installing updates")
    parser.add_argument("--apps-only", "--skip-macos", action="store_true", help="skip softwareupdate")
    args = parser.parse_args()
    if not args.dry_run and os.getenv("UPDATE_MAC_APP_DIRS"):
        parser.error("custom inventory roots are only supported with --dry-run")
    return Updater(args.dry_run).execute(args.apps_only)


if __name__ == "__main__":
    sys.exit(main())
