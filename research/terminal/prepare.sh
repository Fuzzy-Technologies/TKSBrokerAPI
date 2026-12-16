#!/usr/bin/env bash
# Prepare disposable Linux environments for a single interpreter and a shared local wheel.
set -euo pipefail

python=${1:?supply a CPython executable}
wheel=${2:?supply a local TKSBrokerAPI wheel}
root=${3:?supply a new directory}

test -f "$wheel"
mkdir "$root"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$root/cache}"

for engine in plain keys prompt textual observer
do
    uv venv --python "$python" "$root/$engine"
    interpreter="$root/$engine/bin/python"

    if [[ $engine != observer ]]; then
        # The projection, money and serialization modules use the standard library only.
        uv pip install --python "$interpreter" --no-deps "$wheel"
    fi

    case "$engine" in
        plain) continue ;;
        keys) set -- blessed==1.53.0 ;;
        prompt) set -- prompt-toolkit==3.0.53 rich==15.0.0 ;;
        textual) set -- textual==8.2.8 ;;
        observer) set -- pyte==0.8.2 ;;
    esac

    uv pip install --python "$interpreter" --only-binary=:all: \
        --constraints "$(dirname "$0")/constraints.txt" "$@"
done
