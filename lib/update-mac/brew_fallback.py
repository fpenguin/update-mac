"""Conservative cask checks shared by managed upgrades and optional adoption."""
import platform
import re
from pathlib import Path

from detect_app_updates import is_paid_upgrade_ceiling, prerelease

# Only use a cask to take over a non-Homebrew installation on explicit opt-in.
MAPPINGS = {
    "AnythingLLM": ("anythingllm", "com.anythingllm"),
    "Bionic": ("lm-studio-bionic", "ai.elementlabs.bionic"),
    "LM Studio": ("lm-studio", "ai.elementlabs.lmstudio"),
    "LibreWolf": ("librewolf", "net.librewolf.librewolf"),
    "Ollama": ("ollama-app", "com.electron.ollama"),
    "OnyX": ("onyx", "com.titanium.OnyX"),
    "Loom": ("loom", "com.loom.desktop.native"),
    "BetterTouchTool": ("bettertouchtool", "com.hegenberg.BetterTouchTool"),
    "Claude": ("claude", "com.anthropic.claudefordesktop"),
}


def numeric(value):
    """Keep numeric builds separate: 1.2+3 must not equal 1.2.3."""
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)*(?:\+\d+)?", value):
        return None
    version, _, build = value.partition("+")
    parts = list(map(int, version.split(".")))
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts), int(build) if build else None


def version_guard(app, latest, allow_major=False):
    if prerelease(latest) or prerelease(app.version):
        return "preview/beta or early-access channel"
    current, target = numeric(app.version), numeric(latest)
    if not current or not target:
        return "unverified version format"
    if is_paid_upgrade_ceiling(app, latest) or (
        app.path.stem.lower() in {"forklift", "forklift 3"} and current[0][0] == 3 and target[0][0] >= 4
    ):
        return "paid ForkLift upgrade"
    if target[0] < current[0]:
        return "newer version installed"
    if target[0] == current[0]:
        if (current[1] is None) != (target[1] is None):
            return "incomparable build numbers"
        if target[1] == current[1] or target[1] < current[1]:
            return "current"
    if not allow_major and current[0][0] != target[0][0]:
        return "major upgrade; check license"
    return None


def running(path, processes):
    prefix = str(path) + "/"
    return any(line.strip().startswith(prefix) for line in processes.splitlines())


def cask_target(info):
    artifacts = info["artifacts"]
    if not isinstance(artifacts, list) or not artifacts or not all(isinstance(a, dict) for a in artifacts):
        raise ValueError("invalid cask artifacts")
    if any(set(a) - {"app", "target", "uninstall", "zap", "binary", "command_wrapper"}
           for a in artifacts):
        return None
    targets = [a.get("target") for a in artifacts if "app" in a]
    if len(targets) != 1 or not isinstance(targets[0], str):
        return None
    return Path(targets[0])


def cask_version(info, app):
    version, _, build = info["version"].partition(",")
    if "+" in app.version and build.isdigit():
        return version + "+" + build
    return version


def replacement_guard(info, app, latest):
    token, bundle = MAPPINGS[app.path.stem]
    if (app.bundle_id != bundle or app.path != Path("/Applications") / (app.path.stem + ".app")
            or app.path.is_symlink() or app.app_store_candidate):
        return "not the expected standalone app"
    if info["token"] != token or info.get("tap") != "homebrew/cask" or info.get("installed"):
        return "not an unmanaged app with an official cask"
    if (cask_target(info) != app.path or info.get("caveats") or info.get("disabled")
            or info.get("deprecated") or not re.fullmatch("[0-9a-f]{64}", info.get("sha256") or "")):
        return "unverified target, checksum or installer requirements"
    # Never force-overwrite an unrelated CLI, helper or package installer.
    if any(set(a) - {"app", "target", "uninstall", "zap"} for a in info["artifacts"]):
        return "additional install artifacts"
    arch = (info.get("depends_on") or {}).get("arch")
    machine = {"arm64": "arm", "x86_64": "intel"}.get(platform.machine())
    if not machine or (arch and {"type": machine, "bits": 64} not in arch):
        return "unsupported architecture"
    if not numeric(latest) or numeric(cask_version(info, app)) != numeric(latest):
        return "cask does not match scanned version/build"
    return version_guard(app, latest)
