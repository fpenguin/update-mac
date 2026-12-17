#!/bin/zsh

set -e
set -u
set -o pipefail

source_dir="${0:A:h}"
remote_dir=".local/share/update-mac"

if (( $# == 0 )); then
  echo "Usage: $0 host1.local [host2.local ...]"
  echo
  echo "Example:"
  echo "  $0 mac-mini.local laptop.local"
  exit 64
fi

for host in "$@"; do
  if [[ "$host" == -* || "$host" == *[^a-zA-Z0-9.@_-]* || -z "$host" ]]; then
    echo "Invalid SSH host: $host" >&2
    exit 64
  fi
  echo
  echo "== $host =="
  ssh "$host" "mkdir -p '$remote_dir'"
  cd "$source_dir"
  rsync -azR bin/update-mac lib/update-mac/{updater,brew_fallback,detect_app_updates}.py install.sh README.md \
    "$host:$remote_dir/"
  ssh "$host" "cd '$remote_dir' && zsh ./install.sh"
done

echo
echo "Done."
