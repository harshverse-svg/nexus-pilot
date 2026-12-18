#!/usr/bin/env bash
# ultron-wrapper.sh — symlinked to ~/.local/bin/ultron.
# Activates the managed venv and execs the real ultron CLI.

OPENJARVIS_HOME="${OPENJARVIS_HOME:-$HOME/.openjarvis}"
VENV="$OPENJARVIS_HOME/.venv"

if [[ ! -d "$VENV" ]]; then
    echo "ultron: venv not found at $VENV" >&2
    echo "Re-run the installer: curl -fsSL https://codeWithNitish01.github.io/OpenUltron/install.sh | bash" >&2
    exit 1
fi

exec "$VENV/bin/ultron" "$@"
