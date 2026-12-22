"""Run the Bash ownership scope against in-memory API doubles, never Singlebox."""
from pathlib import Path
import subprocess
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'e2e-test'
HARNESS = r'''
set -euo pipefail
SCRIPT_DIR=$1 mode=$2
source "$SCRIPT_DIR/edge_permission.sh"
TESTS_FAILED=0
resident_ids=(ceo pm eng qa cs)
if [[ $mode == missing ]]; then unset resident_ids; fi
curl() { echo UNEXPECTED; return 88; }
assert_status() { if [[ $2 != "$HTTP_STATUS" ]]; then ((++TESTS_FAILED)); fi; }
require_status() { [[ $HTTP_STATUS == "$2" ]]; }
assert_json_eq() { :; } # exact bool and ID validation must not depend on stringification
api_request_headers() {
    local id=${2#/admin/bots/} created=true
    id=${id%/ensure}
    echo "ensure:${id:7:1}"
    HTTP_STATUS=200
    case "$mode:${id:7:1}" in
        existing:b) created=false;;
        string:a) created='"true"';;
        wrong:a) id=ceo;;
    esac
    RESPONSE="{\"created\":$created,\"bot_uuid\":\"$id\"}"
}
api_delete() { echo "delete:$BCS_MOCK_USER_ID:${1:13:1}"; HTTP_STATUS=200; }
api_get() {
    echo "verify:$BCS_MOCK_USER_ID:${1:13:1}"; HTTP_STATUS=404
    if [[ $mode == retained ]]; then HTTP_STATUS=200; fi
}
pair() {
    if [[ $mode == collision ]]; then resident_ids[0]="e2e-ep-a-$1:123"; fi
    _ep_new_bot "e2e-ep-a-$1" 111 protected || return 1
    _ep_new_bot "e2e-ep-b-$1" 222 private || return 1
    [[ $mode != failed ]]
}
if _ep_with_temps pair; then exit 0; else exit 1; fi
'''


class SingleboxOwnershipTests(unittest.TestCase):
    def run_scope(self, mode, expected):
        result = subprocess.run(['bash', '-c', HARNESS, 'scope', str(SCRIPT), mode],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if mode == 'ok' else 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), expected, result.stderr)

    def test_reverse_retirement_after_normal_body_failure_and_bad_404(self):
        for mode in ('ok', 'failed', 'retained'):
            with self.subTest(mode=mode):
                self.run_scope(mode, ['ensure:a', 'ensure:b', 'delete:222:b', 'verify:222:b',
                                      'delete:111:a', 'verify:111:a'])

    def test_never_delete_unowned_or_unverified_bots(self):
        self.run_scope('existing', ['ensure:a', 'ensure:b', 'delete:111:a', 'verify:111:a'])
        self.run_scope('string', ['ensure:a'])
        self.run_scope('wrong', ['ensure:a'])
        self.run_scope('collision', [])
        self.run_scope('missing', [])
