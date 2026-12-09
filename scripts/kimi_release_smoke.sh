#!/bin/sh
# The Kimi release smoke (task #108): the owner's journey on the owner's own Kimi Code key, as
# one command, before a release is tagged. It runs tests/test_kimi_release_smoke.py with its
# opt-in in a home, a git repository and a tmux server of its own under /var/tmp, all removed
# after, and prints a PASS/FAIL table of the steps. Nothing is installed. It spends Kimi Code
# quota: a handful of short prompts.
#
#   scripts/kimi_release_smoke.sh                      # the checkout's dev Python
#   PYTHON=/path/to/venv/bin/python scripts/kimi_release_smoke.sh
#
# The key is read by path from ~/.config/rlx-dev/kimi-code.key (0600) and never printed. The
# run's output is searched for the key's last characters before it is shown: only a count is
# said, and output holding them is not shown at all.
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
python=${PYTHON:-python3}
key_file="$HOME/.config/rlx-dev/kimi-code.key"
if [ ! -f "$key_file" ]; then
	echo "kimi release smoke: no key file at $key_file" >&2
	exit 2
fi

bindir=$(dirname -- "$("$python" -c 'import sys; print(sys.executable)')")
work=$(mktemp -d /var/tmp/kimi-smoke.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 130' INT TERM
log="$work/output.txt"

status=0
(
	cd -- "$here"
	# The checkout's own aisquare first: the agent's board commands run it, not an installed one.
	PATH="$bindir:$PATH" AISQUARE_TEST_KIMI_SMOKE=1 "$python" -m pytest -n 0 -s --tb=short \
		-p no:cacheprovider --basetemp="$work/pytest" tests/test_kimi_release_smoke.py
) >"$log" 2>&1 || status=$?

tail=$(tail -c 9 -- "$key_file" | tr -d '\n')
found=$(grep -cF -- "$tail" "$log" || true)
if [ "$found" != "0" ]; then
	echo "kimi release smoke: the key's last characters are in the output ($found lines): not shown" >&2
	exit 1
fi
cat -- "$log"
echo "key in the output: $found lines"

left=$(find /var/tmp -maxdepth 1 -name 'asq-kimi-smoke-*' -newer "$work" 2>/dev/null | wc -l)
if [ "$left" -ne 0 ]; then
	echo "kimi release smoke: $left smoke directories left under /var/tmp" >&2
	status=1
fi
exit "$status"
