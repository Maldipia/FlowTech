#!/bin/bash
# Double-click to open the TYG Flow dashboard. Close this window to stop it.
# Every launch first updates Flow to the newest version (git pull + any new
# packages) and stops an older dashboard that is still running, so the page you
# see is always the newest build. No internet? It just opens the current version.
# Everything runs inside main() so bash has read the whole file before git pull
# can replace it.

main() {
  cd "$(dirname "$0")" || exit 1
  # Finder starts this without your shell profile: add the usual tool folders.
  export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin"

  if [ -z "$FLOW_UPDATED" ] && git rev-parse --git-dir >/dev/null 2>&1; then
    echo "Checking for updates…"
    local before after branch dirty ok=1
    before=$(git rev-parse HEAD)
    # Your own edits to Flow's files are put aside, then put back after the update.
    dirty=$(git status --porcelain --untracked-files=no)
    [ -n "$dirty" ] && git stash push -q -m "Flow auto-update $(date '+%Y-%m-%d %H:%M')"
    if git rev-parse --abbrev-ref --symbolic-full-name '@{u}' >/dev/null 2>&1; then
      git pull --ff-only --quiet || ok=0
    else
      branch=$(git rev-parse --abbrev-ref HEAD)
      git pull --ff-only --quiet origin "$branch" || ok=0
    fi
    if [ -n "$dirty" ] && ! git stash pop -q 2>/dev/null; then
      git reset -q --hard HEAD
      echo "Some files you changed by hand clash with the update. Your edits are saved:"
      echo "  git stash list   (git stash show -p to see them)"
    fi
    [ $ok -eq 1 ] || echo "Could not update (no internet?). Opening the current version."
    after=$(git rev-parse HEAD)
    if [ "$before" != "$after" ]; then
      echo "Updated: $(git log -1 --format='%h %s' | cut -c1-90)"
      # This launcher may have changed too: run the new one.
      FLOW_UPDATED=1 exec "$PWD/$(basename "$0")" "$@"
    elif [ $ok -eq 1 ]; then
      echo "Already the newest version ($(git rev-parse --short HEAD))."
    fi
  fi

  if [ ! -d .venv ]; then
    echo "First-time setup: creating the Python environment (needs uv: brew install uv)…"
    uv venv --python 3.12 || { echo "Setup failed. Press Return to close."; read -r; exit 1; }
  fi
  # Install packages only when requirements.txt changed since the last install.
  local want have
  want=$(shasum requirements.txt | cut -d' ' -f1)
  have=$(cat .venv/.flow-requirements 2>/dev/null)
  if [ "$want" != "$have" ]; then
    echo "Installing new packages…"
    if uv pip install --python .venv/bin/python -q -r requirements.txt; then
      echo "$want" > .venv/.flow-requirements
    else
      echo "Package install failed (needs uv: brew install uv). Trying to open anyway."
    fi
  fi

  # An older dashboard still running would keep showing the old page: stop it.
  pkill -f "python -m tygflow ui" 2>/dev/null && sleep 1

  source .venv/bin/activate
  python -m tygflow ui
}

main "$@"
exit
