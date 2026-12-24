#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path


TIMEOUT = float(os.environ.get("UPDATE_MAC_DETECT_TIMEOUT", "8"))
USER_AGENT = "update-mac/1.0"
SPARKLE_NS = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
PAID_UPGRADE_MAJOR_CEILINGS = {
    # Never move a ForkLift 3 installation to the paid v4 upgrade.
    "com.binarynights.ForkLift-3": 4,
}


@dataclass
class AppInfo:
    path: Path
    info_path: Path
    name: str
    bundle_id: str
    version: str
    build: str
    sparkle_feed: str
    electron_update: Path | None
    app_store_id: str
    app_store_candidate: bool


@dataclass
class Update:
    name: str
    current: str
    latest: str
    source: str
    detail: str
    path: str


def fetch_text(url: str) -> str:
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("Unsupported feed URL")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(4 * 1024 * 1024)
    return data.decode("utf-8", "replace")


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def read_plist(path: Path) -> dict:
    with path.open("rb") as handle:
        data = plistlib.load(handle)
        if not isinstance(data, dict):
            raise ValueError("Invalid Info.plist")
        return data


def prerelease(value: str) -> bool:
    return bool(re.search(r"(?i)(?:alpha|beta|preview|nightly|canary|early[ -]?access|dev|rc|\d[ab]\d)", value))


def channel_hold(app, latest):
    # Some catalogs strip release-channel suffixes. Scope exceptions to the
    # exact bundle and release, so future stable versions can still appear.
    if app.bundle_id == "com.getdropbox.dropbox" and latest.split(".")[1:2] == ["3"]:
        return "possible Dropbox beta; check stable release"
    if app.bundle_id == "md.obsidian":
        return "check in-app updater; may require early access"
    if app.bundle_id == "org.madebypatrick.apps2samsung" and latest == "3.3.3":
        return "Apps2Samsung 3.3.3-beta"
    if app.bundle_id == "org.fastocr.mac" and app.version == "1.8" and latest == "1.9":
        return "FastOCR beta distribution; stable status unverified"
    if app.bundle_id == "org.hola.hola2e" and latest == "9.99":
        return "unverified HolaVPN version"
    if any(prerelease(v) for v in (app.version, app.build, latest)):
        return "preview/beta or early-access channel"
    return None


def tokenize_version(value: str) -> list[tuple[int, int | str]]:
    value = str(value or "").strip()
    value = re.sub(r"^[vV]", "", value)
    parts: list[tuple[int, int | str]] = []
    for token in re.findall(r"\d+|[A-Za-z]+", value):
        if token.isdigit():
            parts.append((1, int(token)))
        else:
            parts.append((0, token.lower()))
    return parts


def compare_versions(left: str, right: str) -> int:
    left_parts = tokenize_version(left)
    right_parts = tokenize_version(right)
    max_len = max(len(left_parts), len(right_parts))

    for index in range(max_len):
        if index >= len(left_parts):
            right_kind, right_value = right_parts[index]
            if right_kind == 1 and right_value == 0:
                continue
            return 1 if right_kind == 0 and prerelease(right) else -1
        if index >= len(right_parts):
            left_kind, left_value = left_parts[index]
            if left_kind == 1 and left_value == 0:
                continue
            return -1 if left_kind == 0 and prerelease(left) else 1

        left_kind, left_value = left_parts[index]
        right_kind, right_value = right_parts[index]
        if left_kind != right_kind:
            return 1 if left_kind > right_kind else -1
        if left_value != right_value:
            return 1 if left_value > right_value else -1

    return 0


def is_newer(latest: str, current: str) -> bool:
    if not latest or not current:
        return False
    return compare_versions(latest, current) > 0


def major_version(value: str) -> int | None:
    match = re.search(r"\d+", str(value or ""))
    return int(match.group(0)) if match else None


def is_paid_upgrade_ceiling(app: AppInfo, latest: str) -> bool:
    ceiling = PAID_UPGRADE_MAJOR_CEILINGS.get(app.bundle_id)
    latest_major = major_version(latest)
    return ceiling is not None and latest_major is not None and latest_major >= ceiling


def extract_version(value: str) -> str:
    value = str(value or "").strip()
    match = re.search(r"v?(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z._-]+)?)", value)
    if match:
        return match.group(1)
    return value.removeprefix("v").removeprefix("V")


def parse_simple_yaml(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        if not raw_line or raw_line.startswith((" ", "\t", "#")):
            continue
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        value = value.strip().strip("'\"")
        result[key.strip()] = value
    return result


def app_dirs() -> list[Path]:
    raw = os.environ.get("UPDATE_MAC_APP_DIRS")
    if raw:
        return [Path(item).expanduser() for item in raw.split(":") if item]
    return [Path("/Applications"), Path.home() / "Applications"]


def country_code() -> str:
    override = os.environ.get("UPDATE_MAC_APP_STORE_COUNTRY")
    if override:
        return override.lower()

    return "us"


def find_info_plist(app: Path) -> Path | None:
    info = app / "Contents" / "Info.plist"
    if info.exists():
        return info

    wrapper = app / "Wrapper"
    if wrapper.exists():
        for nested_info in wrapper.glob("*.app/Info.plist"):
            return nested_info
        for nested_info in wrapper.glob("*.app/Contents/Info.plist"):
            return nested_info

    return None


def app_store_metadata(app: Path) -> tuple[str, bool]:
    candidates = [
        app / "Contents" / "_MASReceipt" / "receipt",
        app / "Wrapper" / "iTunesMetadata.plist",
    ]
    app_store_id = ""

    metadata = app / "Wrapper" / "iTunesMetadata.plist"
    if metadata.exists():
        try:
            plist = read_plist(metadata)
            app_store_id = str(plist.get("itemId") or "")
        except Exception:
            app_store_id = ""

    return app_store_id, any(candidate.exists() for candidate in candidates)


def discover_apps(errors=None) -> list[AppInfo]:
    apps: list[AppInfo] = []
    seen: set[Path] = set()

    for directory in app_dirs():
        if not directory.exists():
            continue
        # Include vendor subfolders, but never descend into another app.
        paths = list(directory.glob("*.app"))
        for folder in directory.iterdir():
            if folder.suffix != ".app" and folder.is_dir() and not folder.is_symlink():
                paths.extend(folder.glob("*.app"))
        for app in sorted(paths):
            try:
                resolved = app.resolve()
            except (RuntimeError, OSError):
                continue
            if resolved in seen:
                continue
            seen.add(resolved)

            info_path = find_info_plist(app)
            if not info_path:
                continue

            try:
                plist = read_plist(info_path)
            except Exception:
                if errors is not None:
                    errors.append(f"{app}: unreadable Info.plist")
                continue

            app_store_id, app_store_candidate = app_store_metadata(app)
            electron_update = app / "Contents" / "Resources" / "app-update.yml"

            apps.append(
                AppInfo(
                    path=app,
                    info_path=info_path,
                    name=str(
                        plist.get("CFBundleDisplayName")
                        or plist.get("CFBundleName")
                        or app.stem
                    ),
                    bundle_id=str(plist.get("CFBundleIdentifier") or ""),
                    version=str(
                        plist.get("CFBundleShortVersionString")
                        or plist.get("CFBundleVersion")
                        or ""
                    ),
                    build=str(plist.get("CFBundleVersion") or ""),
                    sparkle_feed=str(plist.get("SUFeedURL") or ""),
                    electron_update=electron_update if electron_update.exists() else None,
                    app_store_id=app_store_id,
                    app_store_candidate=app_store_candidate,
                )
            )

    return apps


def sparkle_attr(element: ET.Element, name: str) -> str:
    return (
        element.attrib.get(f"{SPARKLE_NS}{name}")
        or element.attrib.get(f"sparkle:{name}")
        or ""
    )


def normalize_sparkle_short_version(short_version: str, build_version: str) -> str:
    short_version = str(short_version or "").strip()
    build_version = str(build_version or "").strip()
    if build_version:
        short_version = re.sub(
            r"\s*\(" + re.escape(build_version) + r"\)\s*$",
            "",
            short_version,
        )
    return short_version


def detect_sparkle(app: AppInfo) -> Update | None:
    if not app.sparkle_feed.startswith(("http://", "https://")):
        return None

    root = ET.fromstring(fetch_text(app.sparkle_feed))
    if root.find(".//channel") is None:
        raise ValueError("Invalid Sparkle feed")

    best_short_version = ""
    best_build = ""
    system = platform.mac_ver()[0]
    for item in root.findall(".//item"):
        channel = item.findtext(SPARKLE_NS + "channel", "").strip().lower()
        if channel not in {"", "stable", "default"} or re.search(
                r"(?i)\b(alpha|beta|preview|nightly|canary|early[ -]?access|rc)\d*\b", item.findtext("title", "")):
            continue
        minimum = item.findtext(SPARKLE_NS + "minimumSystemVersion", "")
        maximum = item.findtext(SPARKLE_NS + "maximumSystemVersion", "")
        if system and (is_newer(minimum, system) or is_newer(system, maximum)):
            continue
        elements = item.findall("enclosure") or [item]
        for element in elements:
            if sparkle_attr(element, "os").lower() not in {"", "macos", "macosx", "osx"}:
                continue
            def field(key):
                return (sparkle_attr(element, key) or item.findtext(SPARKLE_NS + key)
                        or sparkle_attr(item, key) or "").strip()

            short_version = field("shortVersionString")
            build_version = field("version")
            short_version = normalize_sparkle_short_version(short_version, build_version)
            if (not (short_version or build_version) or prerelease(short_version) or prerelease(build_version)
                    or field("channel").lower() not in {"", "stable", "default"}):
                continue
            if is_paid_upgrade_ceiling(app, short_version or build_version):
                continue
            # A build number is not comparable to a marketing version.
            order = compare_versions(short_version, best_short_version)
            if order > 0 or (order == 0 and compare_versions(build_version, best_build) > 0):
                best_short_version = short_version
                best_build = build_version

    if best_short_version:
        newer = is_newer(best_short_version, app.version) or (
            compare_versions(best_short_version, app.version) == 0
            and best_build
            and app.build
            and is_newer(best_build, app.build)
        )
        latest = best_short_version
        current = app.version
        if compare_versions(best_short_version, app.version) == 0 and best_build:
            latest = f"{best_short_version} build {best_build}"
            current = f"{app.version} build {app.build}"
    else:
        newer = bool(best_build and app.build and is_newer(best_build, app.build))
        latest = f"build {best_build}"
        current = f"build {app.build}" if app.build else app.version

    if newer:
        if is_paid_upgrade_ceiling(app, best_short_version or best_build):
            return None
        return Update(app.name, current, latest, "Sparkle", app.sparkle_feed, str(app.path))

    return None


def detect_electron(app: AppInfo) -> Update | None:
    if not app.electron_update:
        return None

    settings = parse_simple_yaml(app.electron_update.read_text("utf-8", "replace"))
    if settings.get("channel", "latest") not in ("latest", "stable"):
        return None

    provider = settings.get("provider", "").lower()
    latest = ""
    detail = ""
    source = "Electron"

    if provider == "github" and settings.get("owner") and settings.get("repo"):
        if (
            settings["owner"].lower() == "electron-vite"
            and settings["repo"].lower() == "electron-vite-react"
        ):
            return None
        owner = urllib.parse.quote(settings["owner"])
        repo = urllib.parse.quote(settings["repo"])
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        release = fetch_json(api_url)
        latest = extract_version(release.get("tag_name") or release.get("name") or "")
        detail = f"https://github.com/{settings['owner']}/{settings['repo']}/releases/latest"
        source = "Electron/GitHub"
    elif provider == "generic" and settings.get("url"):
        base = settings["url"].rstrip("/") + "/"
        if "github.com/electron-vite/electron-vite-react" in base:
            return None
        arch = "arm64" if platform.machine() == "arm64" else "x64"
        for filename in (f"latest-mac-{arch}.yml", "latest-mac.yml", "latest.yml"):
            try:
                latest_settings = parse_simple_yaml(fetch_text(base + filename))
            except Exception:
                continue
            latest = latest_settings.get("version", "")
            if latest:
                detail = base + filename
                source = "Electron/generic"
                break
    else:
        return None
    if not latest:
        raise ValueError("No Electron version found")

    if latest and not prerelease(latest) and is_newer(latest, app.version):
        if is_paid_upgrade_ceiling(app, latest):
            return None
        return Update(app.name, app.version, latest, source, detail, str(app.path))

    return None


def ignored(app: AppInfo) -> bool:
    names = {name.strip().casefold() for name in os.getenv("UPDATE_MAC_IGNORE", "").split(",")
             if name.strip()}
    return any(value.casefold() in names for value in (app.name, app.path.stem, app.path.name, app.bundle_id))


def detect_app_store(app: AppInfo, country: str) -> Update | None:
    lookup_all = os.environ.get("UPDATE_MAC_APP_STORE_LOOKUP_ALL", "0") == "1"
    if not app.app_store_candidate and not lookup_all:
        return None

    wrapped = "Wrapper" in app.info_path.relative_to(app.path).parts
    query: dict[str, str] = {"country": country, "entity": "software" if wrapped else "macSoftware"}
    if app.app_store_id:
        query["id"] = app.app_store_id
    elif app.bundle_id:
        query["bundleId"] = app.bundle_id
    else:
        return None

    url = "https://itunes.apple.com/lookup?" + urllib.parse.urlencode(query)
    results = fetch_json(url)["results"]
    if not isinstance(results, list):
        raise ValueError("Invalid Store response")
    if not results:
        return None

    selected = None
    for result in results:
        if app.bundle_id and result.get("bundleId") != app.bundle_id:
            continue
        # Universal listings can return the mobile version even for macSoftware.
        if (not wrapped and result.get("kind") == "software"
                and major_version(result.get("version")) != major_version(app.version)):
            continue
        selected = result
        break
    if not selected:
        return None

    latest = str(selected.get("version") or "")
    if latest and is_newer(latest, app.version):
        if is_paid_upgrade_ceiling(app, latest):
            return None
        detail = selected.get("trackViewUrl") or url
        return Update(app.name, app.version, latest, f"App Store lookup ({country.upper()})", detail, str(app.path))

    return None


def main(on_update=None, exclude=()) -> int:
    country = country_code()
    updates: list[Update] = []
    errors = []
    workers = int(os.environ.get("UPDATE_MAC_DETECT_WORKERS", "8"))

    def run_detectors(app):
        found, failed = [], []
        for label, detector in (
            ("Sparkle", detect_sparkle),
            ("Electron", detect_electron),
            ("App Store", lambda item: detect_app_store(item, country)),
        ):
            try:
                update = detector(app)
            except Exception as exc:
                failed.append(f"{app.name} [{label}]: {type(exc).__name__}")
                continue
            if update:
                found.append(update)
        return found, failed

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(run_detectors, app) for app in discover_apps(errors)
                   if app.path not in exclude and not ignored(app)]
        for future in as_completed(futures):
            found, failures = future.result()
            updates.extend(found)
            errors.extend(failures)

    unique: dict[tuple[str, str], Update] = {}
    for update in updates:
        unique[(update.path, update.source)] = update

    updates = sorted(unique.values(), key=lambda item: (item.source, item.name.lower()))

    if not updates and not errors:
        print("No extra app updates detected in supported feeds")
    for update in updates:
        major = major_version(update.latest) != major_version(update.current)
        caution = "; check license" if major and not update.latest.startswith("build ") else ""
        if on_update and on_update(update, caution.lstrip("; ")) is False:
            continue
        print(f"Manual: {update.name}: {update.current} -> {update.latest} [{update.source}{caution}]")
        print(f"    {update.path}")
        if os.environ.get("UPDATE_MAC_DETECT_VERBOSE", "0") == "1":
            print(f"    {update.detail}")

    for error in sorted(errors):
        print(f"Check failed: {error}", file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
