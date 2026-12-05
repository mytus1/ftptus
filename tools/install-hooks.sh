#!/bin/sh
# Run tools/privacy_check.py before every commit in this repository (and its
# worktrees): the staged files and the author before the commit is made, the
# message once it is written; and before every push: every commit it sends.
# Refuses the commit or the push when something personal is found.  Safe to run again; replaces only hooks it wrote itself.
set -eu
cd "$(git rev-parse --show-toplevel)"
hooks="$(git rev-parse --git-common-dir)/hooks"
mkdir -p "$hooks"
marker="# installed by tools/install-hooks.sh"

install_hook() {
    name="$1"; body="$2"
    if [ -e "$hooks/$name" ] && ! grep -q "$marker" "$hooks/$name"; then
        echo "left $hooks/$name alone: it is not one of ours" >&2
        return
    fi
    printf '#!/bin/sh\n%s\n%s\n' "$marker" "$body" > "$hooks/$name"
    chmod +x "$hooks/$name"
    echo "installed $name hook"
}

install_hook pre-commit 'exec python3 "$(git rev-parse --show-toplevel)/tools/privacy_check.py" --staged'
install_hook commit-msg 'exec python3 "$(git rev-parse --show-toplevel)/tools/privacy_check.py" --message "$1"'
install_hook pre-push 'exec python3 "$(git rev-parse --show-toplevel)/tools/privacy_check.py" --push'
