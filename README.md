# update-mac

Preview pending updates, run package managers, and see which apps still need
attention. Runs locally on macOS with zsh and Python 3.9+ (standard library only).

**Start with a preview. Running without flags installs updates, including macOS.**

## Install

Download [update-mac-package.zip](https://github.com/fpenguin/update-mac/releases/latest/download/update-mac-package.zip)
and the [SHA-256 checksum](https://github.com/fpenguin/update-mac/releases/latest/download/update-mac-package.zip.sha256).
In the directory containing both files:

```zsh
shasum -a 256 -c update-mac-package.zip.sha256
```

After checking that the result is OK, extract into a fresh directory:

```zsh
unzip update-mac-package.zip -d update-mac
cd update-mac
zsh ./install.sh
export PATH="$HOME/.local/bin:$PATH"
update-mac --dry-run
```

Alternatively, clone this repo and run `zsh ./install.sh` from its root. The installer
checks for all helpers, copies the command to `~/.local/bin` and its Python files to
`~/.local/lib/update-mac`, and adds a PATH line to `~/.zshrc` if needed.
Re-run it after downloading a new release. To uninstall, remove those specific
files and the PATH line only if you no longer need it.

For another Mac, run the same installer there or enable Remote Login and use
`./install-on-hosts.zsh user@mini.local laptop.local` from the unpacked folder.
This uses SSH and rsync to stage the files at `~/.local/share/update-mac` on each
host and run its installer. It does not run updates or delete unrelated files.

## Commands

| Command | Action |
| --- | --- |
| `update-mac --dry-run` or `--preview` | Scan only. Uses available Homebrew metadata; no upgrades, cleanup, dependency installs or GUI launches. Scans can access the network and refresh caches. |
| `update-mac --apps-only` or `--skip-macos` | Run app and formula updates without Apple's softwareupdate step. Can combine with preview. |
| `update-mac` | Run all passes and install all available system updates using `softwareupdate -ia --verbose`. |
| `update-mac --version` / `--help` | Show version or usage. |
| `update-mac --copy-prompt` | Copy the AI follow-up without asking, if there are unresolved apps. Combine with `--dry-run` for a preview. |
| `update-mac --no-prompt` | Skip the follow-up and leave the clipboard unchanged. |

### AI follow-up

When app updates still need attention, review the prompt at the end of the
run. Press **Enter** to copy just the prompt, then **Command-V** in your AI
assistant. Type **n** and press Enter to skip. You can also select the text
between the markers and press **Command-C**. Over SSH, the clipboard belongs
to the Mac running the command, so manual selection may be easier.
The terminal suggests **GPT-6.3 Astra - Medium reasoning** on ChatGPT Plus
or **Claude Opus 5.5 - Medium effort** on Claude Pro. Both are available
on US$20/month subscriptions, subject to usage limits and regional pricing.
The suggestions are not part of the copied prompt.

The prompt includes app names, bundle IDs, installed and offered versions, sources and
reasons, not raw logs or local paths. Nothing is sent to an AI service by
the script. A preview asks for a plan only. A live run asks an authorized
agent to verify and handle safe updates, or a chat assistant to give steps.
Redirected input or output skips the question and leaves the clipboard
alone unless you explicitly use `--copy-prompt`.
Known beta offers and installed prerelease channels are excluded. If a built-in
feed disagrees with an outstanding version for the same app, both versions
are left for manual verification instead of recommending either in the prompt.

Run as your normal user, not with sudo. Save your work first. macOS and App
Store updates may require authentication, administrator access or a subsequent
restart. The command does not request an automatic restart.

## Coverage and limits

- Homebrew, if present: refresh, upgrade formulae, check greedy outdated casks,
  then clean up. Only target installed single-app casks with a known path.
  Packages, unknown targets, pinned casks and missing apps are left alone.
- Mac App Store: uses `mas` and the account signed in on the Mac. A live run
  installs the CLI via Homebrew if missing. Preview uses `mas outdated`.
- MacUpdater is optional. Searches /Applications, ~/Applications and PATH.
  A full scan runs before targeted Homebrew cask upgrades. Explicit IgnoreApps
  paths are excluded. Finder and widget extensions alone no longer block
  MacUpdater; active Sparkle updaters still take priority. When a MacUpdater
  catalog is available, conflicting or additional feed results appear separately
  for reference, outside the AI prompt.
  Runs the scan and checks the returned app identity and version. Only entries
  marked auto-updatable are sent to its updater. Targeted installs are checked
  against the on-disk bundle ID and version. No MacUpdater binaries are bundled.
- Targeted cask and MacUpdater operations skip running apps, ambiguous versions,
  recognized prereleases, major changes and duplicate bundle IDs by default.
  Scans cover the two Applications directories and one level of vendor folders.
  ForkLift 3 stays below v4 even with the major override. Obsidian and possible
  Dropbox beta builds are left to the vendor. Channel checks are heuristics:
  numeric versions alone cannot establish license eligibility or release channel.
  The independent formula, mas and Apple passes use their own policies.
- Sparkle, Electron and App Store metadata are **reports only**. Use the app's
  Check for Updates command for Sparkle. Equal marketing versions can have
  different build numbers. Some feeds require authentication, have phased
  rollouts or describe a different platform. No scan guarantees complete coverage.
- Scans contact app-provided feed URLs, GitHub and Apple as applicable. Apple
  lookups include an app ID or bundle ID. An existing `GITHUB_TOKEN` is used only
  for GitHub API requests. Verbose feed URLs may be private; redact logs before sharing.
- Exit 0 means attempted checks completed, not that every app is current.
  Skips and manual items are informational. Failed commands, verification or
  metadata checks return 1 after other independent passes; invalid options return 2.

## Settings

Prefix a command with a setting, for example
`UPDATE_MAC_DETECT_VERBOSE=1 update-mac --dry-run --apps-only`.

| Variable | Effect |
| --- | --- |
| `UPDATE_MAC_IGNORE="App One,App Two"` | Skip exact display names, app filenames or bundle IDs (case insensitive) in targeted cask upgrades, MacUpdater and built-in feed checks. Does not control bulk mas, brew output or system updates. |
| `UPDATE_MAC_APP_STORE_COUNTRY=us` | Metadata storefront (default US regardless of locale). Does not switch accounts. |
| `UPDATE_MAC_MAS_ACCURATE=1` | Accurate live mas checks; may initiate downloads and dialogs. Ignored in preview. |
| `UPDATE_MAC_FORCE_QUIT=1` | Allow MacUpdater to quit running apps. Risk of unsaved work loss. |
| `UPDATE_MAC_FORCE_MAJOR=1` | Permit MacUpdater major upgrades. Check paid licenses first. |
| `UPDATE_MAC_REPLACE_WITH_HOMEBREW=1` | Opt into forced Homebrew takeover of eligible manual MacUpdater entries. Review with preview first. |
| `UPDATE_MAC_INSTALL_MACUPDATER=1` | Attempt to install the optional MacUpdater cask if available. |
| `UPDATE_MAC_OPEN_GUI_UPDATERS=1` | Open Mole, Pearcleaner and MacUpdater after a live run. |
| `UPDATE_MAC_DETECT_THIRD_PARTY=0` | Skip extra feed checks. |
| `UPDATE_MAC_DETECT_VERBOSE=1` | Include feed URLs. |
| `UPDATE_MAC_DETECT_WORKERS=8`, `UPDATE_MAC_DETECT_TIMEOUT=8` | Worker count and per-request timeout in seconds. |
| `UPDATE_MAC_APP_STORE_LOOKUP_ALL=1` | Include non-Store apps in Apple lookups; can produce false positives. |
| `UPDATE_MAC_APP_DIRS` | Colon-separated inventory roots for previews only. Does not limit external scanners. |
| `UPDATE_MAC_DETECTOR_PATH` | Execute a trusted custom Python detector instead of the bundled report, even in preview. |

The opt-in takeover replaces a standalone app with `brew install --cask --force`.
Unlike earlier local scripts, it requires a matching scan, an allowlisted path
and bundle ID, the official tap, a checksum, a compatible declared architecture,
a matching version/build, and no extra installer artifacts or caveats. It never
takes over NordVPN's package installer. See [the checks](lib/update-mac/brew_fallback.py).
Back up app data before enabling this; no automatic rollback is provided.

## Tests

```zsh
python3 -B -m unittest discover -s tests
```

The tests use temporary app bundles, mock feeds and fake update commands.
They do not perform software upgrades.
