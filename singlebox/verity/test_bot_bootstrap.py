"""Retry a partial first start in fresh shells, with no real rule host or CLI."""

import json
import unittest
from unittest.mock import patch

if __package__:
    from . import test_bot_lifecycle as lifecycle
else:
    import test_bot_lifecycle as lifecycle


# Exercise the actual readiness, snapshot, rollback, onboard and clean paths.
# The lifecycle fixture checks every shell's exit status, diagnostics, identities,
# files and token leakage, including any new progress or temporary files.
STUBS = r'''
bootstrap_attempt() {
    local scenario="$1" started=false manifest="$BOTS_PROFILE_DIR/bots.json"
    jq '.version = 2 | .name = "rules" | .bots[] |= (del(.source) |
        .runtime = {type:"rule",behavior:{type:"echo",repeat:1}})' "$manifest" > rules.json || return 1
    mv rules.json "$manifest" || return 1
    : > events
    : > errors
    log_error() { echo "$*" >> errors; }
    BCS_LOCAL_BOTS_READY_TIMEOUT=1
    sleep() { :; }
    resolve_bcs_server_env() { :; }
    bcs_health_ready() { :; }
    bots_dynamic_validate_v2_manifest() { :; }
    bots_dynamic_rule_profile_ready() { [ "$started" = true ] && [ -f "$(bcs_bot_profile_dir "$1")/.bcs/session.json" ]; }
    bcs_cli_path() { echo fixture_cli; }
    fixture_cli() {
        if [ "$3" = onboard ]; then
            echo "onboard ${BOT_DATA_DIR##*/}" >> events
            [ "$scenario" != rejected ]
        fi
    }
    register() (
        set +x
        umask 077
        local path="$(bcs_bot_profile_dir "$1")/.bcs/session.json"
        [ ! -e "$path" ] || return 0
        echo "register $1" >> events
        jq -n --arg id "$2" --arg token "DUMMY-$1" --arg url "$BCS_API_BASE_URL" \
            '{bot_uuid:$id,token:$token,api_base_url:$url}' > "$path"
    )
    bots_dynamic_start_rule_host() {
        started=true
        echo start >> events
        register first bot_23456789 || return 1
        case "$scenario" in
            timeout) return 0 ;;
            failed) return 1 ;;
            write_error) mkdir "$(bots_bootstrap_file)"; return ;;
            replaced)
                local path="$(bcs_bot_profile_dir first)/.bcs/session.json"
                jq '.bot_uuid = "bot_deadbeef"' "$path" > "$path.new" && mv "$path.new" "$path" || return 1
                ;;
        esac
        register second bot_12345678
    }
    bots_dynamic_stop_rule_host() { started=false; echo stop >> events; }
    if [ "$scenario" = clean ]; then bots_clean; else bots_start; fi
}
'''.replace('DUMMY', lifecycle.SESSION_MARKER)


class BotBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.fixture = lifecycle.BotLifecycleTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.add_bot('first', lifecycle.RESIDENT, 'resident')
        self.fixture.add_bot('second', lifecycle.TEMP)  # implicit resident
        self.first, self.second = self.fixture.sessions
        self.first.unlink()
        self.second.unlink()
        self.profiles = self.fixture.runtime / 'profiles'

    def attempt(self, scenario, events, *, ok=False, missing=('second',), error=''):
        with patch.object(lifecycle, 'SHELL', STUBS + lifecycle.SHELL):
            self.fixture.invoke('bootstrap_attempt', scenario, ok=ok, removed=missing)
        self.assertEqual((self.fixture.root / 'events').read_text().splitlines(), events)
        if error:
            self.assertIn(error, (self.fixture.root / 'errors').read_text())
        self.assertEqual(self.fixture.calls, [])

    def partial(self):
        self.attempt('timeout', ['start', 'register first', 'stop'], error='did not become ready')
        record, = self.profiles.glob('.singlebox-bootstrap-*.json')
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        return record

    def recover(self):
        self.attempt('recover', ['onboard first', 'start', 'register second', 'onboard first', 'onboard second'],
                     ok=True, missing=())
        self.assertEqual(list(self.profiles.glob('.singlebox-bootstrap-*.json')), [])

    def test_retry_keeps_first_uuid_and_only_registers_second_once(self):
        self.partial()
        self.recover()
        self.second.unlink()
        self.attempt('recover', [], error='Partial dynamic bot sessions')

    def test_clean_and_repeated_failures_do_not_lose_retry_or_bypass_onboard(self):
        record = self.partial()
        self.attempt('clean', ['stop'], ok=True)
        self.assertTrue(record.is_file())
        self.attempt('rejected', ['onboard first'], error='onboard failed')
        self.attempt('timeout', ['onboard first', 'start', 'stop'], error='did not become ready')
        self.recover()

    def test_early_host_failure_also_records_registrations(self):
        self.attempt('failed', ['start', 'register first'])
        self.recover()

    def test_historical_missing_resident_without_progress_is_not_a_first_start(self):
        self.first.write_text(json.dumps(self.fixture.sessions[self.first]))
        self.attempt('recover', [], error='Partial dynamic bot sessions')

    def test_progress_cannot_replace_the_already_registered_resident(self):
        self.partial()
        self.first.unlink()
        self.attempt('recover', [], missing=('first', 'second'), error='changed bot identities')
        data = self.fixture.sessions[self.first]
        data['bot_uuid'] = 'bot_deadbeef'
        self.first.write_text(json.dumps(data))
        self.attempt('recover', [], error='changed bot identities')

    def test_retry_restores_original_if_host_changes_uuid(self):
        self.partial()
        self.attempt('replaced', ['onboard first', 'start', 'register second', 'stop'],
                     missing=(), error='bot_uuid changed')
        self.attempt('recover', ['onboard first', 'onboard second', 'start', 'onboard first', 'onboard second'],
                     ok=True, missing=())

    def test_progress_does_not_override_pending_purge_or_changed_manifest(self):
        record = self.partial()
        pending = self.first.with_name('purge-pending.json')
        pending.touch()
        self.attempt('recover', [], error='pending purge')
        pending.unlink()
        self.fixture.bots[1]['name'] = 'another bot'
        self.attempt('recover', [], error='changed bot identities')
        self.fixture.bots[1]['name'] = 'name-second'
        record.write_text('{')
        self.attempt('recover', [], error='Invalid first-start progress')

    def test_checkpoint_write_failure_is_visible_and_not_permission_to_retry(self):
        self.attempt('write_error', ['start', 'register first', 'stop'], error='Failed to save first-start progress')
        self.attempt('recover', [], error='Invalid first-start progress')


if __name__ == '__main__':
    unittest.main()
