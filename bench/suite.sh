#!/bin/zsh
# The full test suite in one pool: zsh bench/suite.sh [workers]. Settings go in a throwaway folder, never the real one.
cd "${0:A:h}/.." || exit 1
out=$(mktemp -d "${TMPDIR:-/tmp}/mt-suite.XXXXXX")
export MINI_TERMINAL_HOME=$out/home
.venv/bin/pytest -q -n "${1:-16}" --dist worksteal > $out/all 2>&1
code=$?
grep "^FAILED\|^ERROR" $out/all
tail -1 $out/all
echo "Full output: $out/all"
exit $code
