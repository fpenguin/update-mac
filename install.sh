#!/bin/zsh

set -e
set -u
set -o pipefail

source_dir="${0:A:h}"
install_bin="$HOME/.local/bin"
install_lib="$HOME/.local/lib/update-mac"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! python3 -EB -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "Install Python 3.9 or later first." >&2
  exit 1
fi

helpers=(updater.py detect_app_updates.py brew_fallback.py)
for file in bin/update-mac ${^helpers/#/lib\/update-mac\/}; do
  if [[ ! -s "$source_dir/$file" ]]; then
    echo "Missing $file. Download the complete release before installing." >&2
    exit 1
  fi
done

install -d "$install_bin" "$install_lib"
for helper in "${helpers[@]}"; do
  install -m 644 "$source_dir/lib/update-mac/$helper" "$install_lib/$helper"
done
install -m 755 "$source_dir/bin/update-mac" "$install_bin/update-mac"

zshrc="$HOME/.zshrc"
path_line='export PATH="$HOME/.local/bin:$PATH"'
if [[ ! -f "$zshrc" ]] || ! grep -Fq '$HOME/.local/bin' "$zshrc"; then
  {
    echo
    echo "# update-mac"
    echo "$path_line"
  } >> "$zshrc"
  echo "Added ~/.local/bin to $zshrc"
fi

echo "Installed update-mac to $install_bin/update-mac"
echo "Open a new terminal, or run: export PATH=\"\$HOME/.local/bin:\$PATH\""
