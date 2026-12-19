#!/usr/bin/env bash
# Shinken unit test runner.
#
# Replaces the old nosetests/jenkins/travis scripts (test/jenkins/,
# quick_tests.sh, test_suite.sh, test.sh). Runs every test/test_*.py in
# its own Python process so tests cannot leak state into each other,
# cleans up daemon pid files between runs, and prints a summary.
# Exit status is non-zero if any test fails.
#
# Usage:
#   test/run_tests.sh [test_file ...]   # default: all test/test_*.py
#
# Environment:
#   PYTHON    interpreter to use (default: .venv/bin/python if present,
#             else python3)
#   TIMEOUT   per-test timeout in seconds (default: 300)

set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

if [ -z "${PYTHON:-}" ]; then
    if [ -x "$ROOT/.venv/bin/python" ]; then
        PYTHON="$ROOT/.venv/bin/python"
    else
        PYTHON=python3
    fi
elif [ "${PYTHON:0:1}" != "/" ]; then
    PYTHON="$ROOT/$PYTHON"
fi
TIMEOUT=${TIMEOUT:-300}

tests=("$@")
if [ ${#tests[@]} -eq 0 ]; then
    tests=(test/test_*.py)
fi

# Kill daemons left behind by a test (recorded in pid files) and remove
# the files, so the next test starts from a clean slate.
cleanup() {
    local pidfile
    while IFS= read -r pidfile; do
        kill "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null
    done < <(find test -name '*.pid' 2>/dev/null)
    find test -name '*.pid' -delete 2>/dev/null
    # A failed test can leave its daemon running after deleting its own
    # pid file (observed with test_scheduler_init: the residual arbiter
    # keeps the port and makes the next run fail with "No such process").
    # Kill processes launched from the test directory: their config path
    # is the relative "etc/", never the packaged /etc/shinken. This
    # pattern cannot match this script or the test processes themselves
    # (their cmdline is "python test_xxx.py").
    #
    # SIGKILL, not SIGTERM: the arbiter can survive SIGTERM (its
    # shutdown path spins instead of exiting when its HTTP port is
    # already taken), so a graceful kill leaves the residue holding the
    # port for the next test.
    #
    # The pattern matches the daemon scripts launched from the test
    # directory (bin/shinken-<daemon> -c etc/...); the .py symlinks
    # were removed, so no .py suffix anymore.
    pkill -9 -f 'bin/shinken-[a-z]+ -c etc/' 2>/dev/null
    return 0
}

failures=()
count=0

for t in "${tests[@]}"; do
    name=$(basename "$t")
    count=$((count + 1))
    cleanup
    printf ' - %-55s' "$name"
    if output=$(cd test && timeout "$TIMEOUT" "$PYTHON" "$name" 2>&1); then
        printf '\033[32m[ OK ]\033[0m\n'
    else
        status=$?
        printf '\033[31m[ FAILED exit=%s ]\033[0m\n' "$status"
        echo "$output" | tail -40
        failures+=("$name")
    fi
done
cleanup

echo
echo "$count test files run, ${#failures[@]} failed"
if [ ${#failures[@]} -gt 0 ]; then
    printf 'Failed: %s\n' "${failures[@]}"
    exit 1
fi
