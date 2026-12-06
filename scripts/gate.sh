#!/bin/bash
# Offline pre-merge gate. Run from anywhere; paths resolve from the repo root.
#
#   scripts/gate.sh          # Ansible, Compose, unit tests, Python/shell/Ansible lint
#   scripts/gate.sh --docs   # also Markdown lint and local link check
#
# Requires the Python 3.14 venv from requirements-controller.txt plus
# requirements-lint.txt (ansible-lint, ruff). shellcheck and, for --docs,
# Node.js/npx and lychee must be on PATH.
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ -x .venv/bin/python ]]; then
	PY=.venv/bin/python
else
	PY=${PYTHON:-python3.14}
fi

run() {
	printf '\n== %s\n' "$*"
	"$@"
}

run "$PY" tests/check_ansible.py
run "$PY" tests/check_compose.py
run "$PY" -m unittest discover -s tests -p 'test_*.py'

command -v "$PY" >/dev/null || { echo "missing: $PY" >&2; exit 1; }
"$PY" -m ruff --version >/dev/null 2>&1 || {
	echo "missing ruff; install requirements-lint.txt into the venv" >&2
	exit 1
}
run "$PY" -m ruff check scripts tests roles

command -v shellcheck >/dev/null || { echo "missing: shellcheck" >&2; exit 1; }
mapfile -d '' SHELL_SCRIPTS < <(find roles scripts -name '*.sh' -not -name '*.j2' -print0)
if ((${#SHELL_SCRIPTS[@]})); then
	run shellcheck -S warning "${SHELL_SCRIPTS[@]}"
fi

"$PY" -m ansiblelint --version >/dev/null 2>&1 || {
	echo "missing ansible-lint; install requirements-lint.txt into the venv" >&2
	exit 1
}
# Lint with a throwaway config: the repository ansible.cfg references the local
# vault password file, and lint never needs to decrypt a value.
LINT_TMP=$(mktemp -d)
trap 'rm -rf "$LINT_TMP"' EXIT
cat > "$LINT_TMP/ansible.cfg" <<EOF
[defaults]
roles_path = $PWD/roles
inject_facts_as_vars = false
retry_files_enabled = false
collections_scan_sys_path = false
local_tmp = $LINT_TMP/tmp
EOF
ANSIBLE_CONFIG="$LINT_TMP/ansible.cfg" run "$PY" -m ansiblelint --offline playbooks/

if [[ ${1:-} == "--docs" ]]; then
	command -v npx >/dev/null || { echo "missing: npx" >&2; exit 1; }
	command -v lychee >/dev/null || { echo "missing: lychee" >&2; exit 1; }
	run npx --yes markdownlint-cli2@0.24.2 '*.md' 'docs/**/*.md' 'files/**/*.md' '.github/**/*.md'
	run lychee --offline --include-fragments --no-progress '*.md' 'docs/**/*.md' 'files/**/*.md' '.github/**/*.md'
fi

printf '\nAll requested checks passed.\n'
