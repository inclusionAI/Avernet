"""Retry a partial first start in fresh shells, with no real rule host or CLI."""

import json
import os
import signal
import time
import unittest
from pathlib import Path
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


OPENCLAW_STUBS = r'''
openclaw_attempt() {
    local attempt="$1"
    local root="$(dirname "$BOTS_PROFILE_DIR")"
    local running="$root/running"
    local session_first="$(bcs_bot_profile_dir first)/.bcs/session.json"
    local session_second="$(bcs_bot_profile_dir second)/.bcs/session.json"
    : > "$root/events"
    : > "$root/errors"
    mkdir -p "$running"
    log_error() { echo "$*" >> "$root/errors"; }
    log_info() { :; }
    log_warn() { :; }
    BCS_LOCAL_BOTS_READY_TIMEOUT=1
    sleep() { :; }
    resolve_bcs_server_env() { :; }
    bcs_health_ready() { :; }
    ensure_local_no_proxy() { :; }
    setup_bcn_plugin() { :; }
    bots_dynamic_setup_profile() {
        local name="$1" profile="$2" port="$3" source="$4"
        mkdir -p "$(bcs_bot_profile_dir "$profile")"
        jq -n --arg id "$name" --arg url "ws://127.0.0.1:${BCS_PORT}/ws/bot" \
            --arg ws "$(bots_dynamic_workspace_dir "$name" "$profile" "$source")" --argjson port "$port" '
            {channels:{bcs:{enabled:true,bcsUrl:$url,botId:$id}},
             agents:{defaults:{workspace:$ws}},
             gateway:{port:$port,mode:"local"}}' > "$(bcs_bot_profile_dir "$profile")/openclaw.json"
    }
    bots_dynamic_onboard() {
        echo "onboard ${1:-all}${2:+ $2}" >> "$root/events"
        return 0
    }
    register() (
        set +x
        umask 077
        local path="$(bcs_bot_profile_dir "$1")/.bcs/session.json"
        [ ! -e "$path" ] || return 0
        echo "register $1" >> "$root/events"
        jq -n --arg id "$2" --arg token "DUMMY-$1" --arg url "$BCS_API_BASE_URL" \
            '{bot_uuid:$id,token:$token,api_base_url:$url}' > "$path"
    )
    port_is_listening() { [ -f "$running/$1" ]; }
    bots_dynamic_runtime_matches() { [ -f "$running/$3" ]; }
    stop_port_processes_if_owned() {
        echo "stop $1" >> "$root/events"
        rm -f "$running/$1"
    }
    bots_dynamic_start_openclaw() {
        local name="$1" profile="$2" port="$3"
        echo "start $profile" >> "$root/events"
        : > "$running/$port"
        if [ "$profile" = first ]; then
            register first bot_23456789 || return 1
        elif [ "$profile" = second ] && [ "$attempt" = retry ]; then
            register second bot_12345678 || return 1
        fi
    }
    if [ "$attempt" = reconnect ]; then
        # A late reconnect may write a session only while its gateway is alive.
        if [ -f "$running/31002" ]; then
            register second bot_12345678 || return 1
        fi
        return 0
    fi
    bots_start
}
'''.replace('DUMMY', lifecycle.SESSION_MARKER)


FAKE_GATEWAY = r'''import json
import os
import signal
import sys
import time

args = sys.argv[1:]
profile = args[args.index('--profile') + 1]
port = args[args.index('--port') + 1]
root = os.environ['FAKE_ROOT']
with open(os.path.join(root, 'pids', profile), 'w') as stream:
    stream.write(str(os.getpid()))
with open(os.path.join(root, 'scenario-' + profile)) as stream:
    scenario = stream.read().strip()
if scenario == 'stop_failure':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
running = os.path.join(root, 'running', port)
release = os.path.join(root, 'release')


def listen():
    with open(running, 'w') as stream:
        stream.write(str(os.getpid()))


def register():
    session = os.path.join(os.environ['BOT_DATA_DIR'], '.bcs', 'session.json')
    if os.path.exists(session):
        return
    os.makedirs(os.path.dirname(session), exist_ok=True)
    with open(os.path.join(root, 'uuids', profile)) as stream:
        uuid = stream.read().strip()
    data = dict(bot_uuid=uuid, token=os.environ['FAKE_TOKEN'] + '-' + profile,
                api_base_url=os.environ['BCS_API_BASE_URL'])
    with open(session, 'w') as stream:
        json.dump(data, stream)
    with open(os.path.join(root, 'registrations-' + profile), 'a') as stream:
        stream.write(profile + '\n')


if scenario in ('ok', 'stop_failure'):
    listen()
if scenario in ('delayed', 'stop_failure'):
    while not os.path.exists(release):
        time.sleep(0.02)
if scenario == 'delayed':
    listen()
if scenario in ('ok', 'delayed', 'stop_failure'):
    register()
if scenario == 'child_delayed':
    child = os.fork()
    if child == 0:
        with open(os.path.join(root, 'pids', profile + '-child'), 'w') as stream:
            stream.write(str(os.getpid()))
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while not os.path.exists(release):
            time.sleep(0.02)
        listen()
        register()
        while True:
            time.sleep(0.05)

    def forward(signum, frame):
        try:
            os.kill(child, signal.SIGTERM)
        except OSError:
            pass
        os._exit(0)

    signal.signal(signal.SIGTERM, forward)
while True:
    time.sleep(0.05)
'''

GATEWAY_STUBS = r'''
gateway_attempt() {
    local attempt="$1"
    local root="$(dirname "$BOTS_PROFILE_DIR")"
    local running="$root/running"
    : > "$root/events"
    : > "$root/errors"
    mkdir -p "$running" "$root/pids" "$root/uuids"
    export FAKE_ROOT="$root"
    export FAKE_GATEWAY="$root/fake_gateway.py"
    log_error() { echo "$*" >> "$root/errors"; }
    log_info() { :; }
    log_warn() { :; }
    BCS_LOCAL_BOTS_READY_TIMEOUT=1
    sleep() { command sleep 0.05; }
    resolve_bcs_server_env() { :; }
    bcs_health_ready() { :; }
    ensure_local_no_proxy() { :; }
    setup_bcn_plugin() { :; }
    bots_dynamic_setup_profile() {
        local name="$1" profile="$2" port="$3" source="$4"
        mkdir -p "$(bcs_bot_profile_dir "$profile")"
        jq -n --arg id "$name" --arg url "ws://127.0.0.1:${BCS_PORT}/ws/bot" \
            --arg ws "$(bots_dynamic_workspace_dir "$name" "$profile" "$source")" --argjson port "$port" '
            {channels:{bcs:{enabled:true,bcsUrl:$url,botId:$id}},
             agents:{defaults:{workspace:$ws}},
             gateway:{port:$port,mode:"local"}}' > "$(bcs_bot_profile_dir "$profile")/openclaw.json"
    }
    bots_dynamic_onboard() {
        echo "onboard ${1:-all}${2:+ $2}" >> "$root/events"
        return 0
    }
    port_is_listening() {
        local port="$1" pid
        [ -f "$running/$port" ] || return 1
        pid="$(cat "$running/$port" 2>/dev/null)" || return 1
        [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
    }
    bots_dynamic_runtime_matches() { port_is_listening "$3"; }
    stop_port_processes_if_owned() {
        echo "stop $1" >> "$root/events"
        return 0
    }
    start_in_detached_session() {
        exec python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
            python3 "$FAKE_GATEWAY" "$@"
    }
    if [ "${TEST_PS_FAILURE:-0}" = 1 ]; then
        ps() { return 1; }
    fi
    if [ "$attempt" = retry ]; then
        echo ok > "$root/scenario-second"
    fi
    bots_start
}
'''


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return Path(f'/proc/{pid}/stat').read_text().split()[2] != 'Z'
    except OSError:
        return True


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
        self.addCleanup(self.kill_gateways)

    def kill_gateways(self):
        for path in (self.fixture.root / 'pids').glob('*'):
            try:
                os.kill(int(path.read_text()), signal.SIGKILL)
            except (ValueError, OSError):
                pass

    def gateway_attempt(self, scenario, *, attempt='first', ok=False, removed=('second',), env=None):
        root = self.fixture.root
        (root / 'uuids').mkdir(exist_ok=True)
        (root / 'uuids/first').write_text(lifecycle.RESIDENT + '\n')
        (root / 'uuids/second').write_text(lifecycle.TEMP + '\n')
        (root / 'scenario-first').write_text('ok\n')
        (root / 'scenario-second').write_text(scenario + '\n')
        (root / 'fake_gateway.py').write_text(FAKE_GATEWAY)
        merged_env = {'FAKE_TOKEN': lifecycle.SESSION_MARKER, **(env or {})}
        with patch.object(lifecycle, 'SHELL', GATEWAY_STUBS + lifecycle.SHELL):
            self.fixture.invoke('gateway_attempt', attempt, ok=ok, removed=removed,
                                env=merged_env)
        return root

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

    def test_openclaw_timeout_rollback_stops_gateways_before_retry(self):
        with patch.object(lifecycle, 'SHELL', OPENCLAW_STUBS + lifecycle.SHELL):
            self.fixture.invoke('openclaw_attempt', 'first', ok=False, removed=('second',))
            events = (self.fixture.root / 'events').read_text().splitlines()
            self.assertEqual(events, ['start first', 'register first', 'start second',
                                      'stop 31001', 'stop 31002'])
            record, = self.profiles.glob('.singlebox-bootstrap-*.json')
            state = json.loads(record.read_text())
            self.assertEqual(state['bots']['first']['uuid'], lifecycle.RESIDENT)
            self.assertIsNone(state['bots']['second']['uuid'])
            self.assertFalse(self.second.exists())

            self.fixture.invoke('openclaw_attempt', 'reconnect', ok=True, removed=('second',))
            self.assertEqual((self.fixture.root / 'events').read_text().splitlines(), [])
            self.assertFalse(self.second.exists())

            self.fixture.invoke('openclaw_attempt', 'retry', ok=True)
            events = (self.fixture.root / 'events').read_text().splitlines()
            self.assertEqual(events.count('register first'), 0)
            self.assertEqual(events.count('register second'), 1)
            self.assertNotIn('stop 31001', events)
            self.assertNotIn('stop 31002', events)
            self.assertEqual(json.loads(self.first.read_text())['bot_uuid'], lifecycle.RESIDENT)
            self.assertEqual(json.loads(self.second.read_text())['bot_uuid'], lifecycle.TEMP)
            self.assertEqual(list(self.profiles.glob('.singlebox-bootstrap-*.json')), [])

    def test_checkpoint_write_failure_is_visible_and_not_permission_to_retry(self):
        self.attempt('write_error', ['start', 'register first', 'stop'], error='Failed to save first-start progress')
        self.attempt('recover', [], error='Invalid first-start progress')

    def test_rollback_kills_delayed_gateway_before_saving_progress(self):
        root = self.gateway_attempt('delayed')
        record, = self.profiles.glob('.singlebox-bootstrap-*.json')
        state = json.loads(record.read_text())
        self.assertEqual(state['bots']['first']['uuid'], lifecycle.RESIDENT)
        self.assertIsNone(state['bots']['second']['uuid'])
        self.assertFalse(self.second.exists())
        self.assertFalse(process_alive(int((root / 'pids/second').read_text())))
        (root / 'release').write_text('go')
        time.sleep(0.2)
        self.assertFalse(self.second.exists())
        self.gateway_attempt('ok', attempt='retry', ok=True, removed=())
        self.assertFalse(record.exists())
        self.assertEqual(json.loads(self.first.read_text())['bot_uuid'], lifecycle.RESIDENT)
        self.assertEqual(json.loads(self.second.read_text())['bot_uuid'], lifecycle.TEMP)
        self.assertEqual((root / 'registrations-first').read_text().splitlines(), ['first'])
        self.assertEqual((root / 'registrations-second').read_text().splitlines(), ['second'])

    def test_rollback_kills_gateway_that_ignores_stop_before_saving_progress(self):
        root = self.gateway_attempt('stop_failure')
        record, = self.profiles.glob('.singlebox-bootstrap-*.json')
        state = json.loads(record.read_text())
        self.assertEqual(state['bots']['first']['uuid'], lifecycle.RESIDENT)
        self.assertIsNone(state['bots']['second']['uuid'])
        self.assertFalse(self.second.exists())
        self.assertFalse(process_alive(int((root / 'pids/second').read_text())))
        (root / 'release').write_text('go')
        time.sleep(0.2)
        self.assertFalse(self.second.exists())
        self.gateway_attempt('ok', attempt='retry', ok=True, removed=())
        self.assertFalse(record.exists())
        self.assertEqual(json.loads(self.first.read_text())['bot_uuid'], lifecycle.RESIDENT)
        self.assertEqual(json.loads(self.second.read_text())['bot_uuid'], lifecycle.TEMP)
        self.assertEqual((root / 'registrations-first').read_text().splitlines(), ['first'])
        self.assertEqual((root / 'registrations-second').read_text().splitlines(), ['second'])

    def test_rollback_reaps_delayed_gateway_child_before_saving_progress(self):
        root = self.gateway_attempt('child_delayed')
        record, = self.profiles.glob('.singlebox-bootstrap-*.json')
        state = json.loads(record.read_text())
        self.assertEqual(state['bots']['first']['uuid'], lifecycle.RESIDENT)
        self.assertIsNone(state['bots']['second']['uuid'])
        self.assertFalse(self.second.exists())
        self.assertFalse(process_alive(int((root / 'pids/second').read_text())))
        child_pid = int((root / 'pids/second-child').read_text())
        self.assertFalse(process_alive(child_pid))
        (root / 'release').write_text('go')
        time.sleep(0.2)
        self.assertFalse(self.second.exists())
        self.gateway_attempt('ok', attempt='retry', ok=True, removed=())
        self.assertFalse(record.exists())
        self.assertEqual(json.loads(self.first.read_text())['bot_uuid'], lifecycle.RESIDENT)
        self.assertEqual(json.loads(self.second.read_text())['bot_uuid'], lifecycle.TEMP)
        self.assertEqual((root / 'registrations-first').read_text().splitlines(), ['first'])
        self.assertEqual((root / 'registrations-second').read_text().splitlines(), ['second'])

    def test_tracked_targets_treat_zombie_only_group_as_exited(self):
        stubs = r'''
group_alive_attempt() {
    local scenario="$1" args
    ps() {
        args="$*"
        case "$scenario" in
            zombies)
                [[ "$args" == *"pgid=,stat="* ]] && { printf ' 4242 Z\n'; return 0; }
                return 1 ;;
            running)
                [[ "$args" == *"pgid=,stat="* ]] && { printf ' 4242 S\n'; return 0; }
                return 1 ;;
            psfail) return 1 ;;
        esac
    }
    kill() {
        [ "$1" = "-0" ] && [ "$2" = "--" ] && [ "$3" = "-4242" ] && return 0
        return 1
    }
    if bots_tracked_targets_alive 4242 4242 ""; then echo alive; else echo gone; fi
}
'''
        for scenario, expected in (('zombies', 'gone'), ('running', 'alive'), ('psfail', 'alive')):
            with patch.object(lifecycle, 'SHELL', stubs + lifecycle.SHELL):
                result = self.fixture.invoke('group_alive_attempt', scenario, removed=('first', 'second'))
            self.assertIn(expected, result.splitlines()[-1])

    def test_rollback_stops_gateways_when_ps_status_query_fails(self):
        started = time.monotonic()
        root = self.gateway_attempt('delayed', env={'TEST_PS_FAILURE': '1'})
        self.assertLess(time.monotonic() - started, 10)
        record, = self.profiles.glob('.singlebox-bootstrap-*.json')
        state = json.loads(record.read_text())
        self.assertEqual(state['bots']['first']['uuid'], lifecycle.RESIDENT)
        self.assertIsNone(state['bots']['second']['uuid'])
        self.assertFalse(self.second.exists())
        self.assertFalse(process_alive(int((root / 'pids/first').read_text())))
        self.assertFalse(process_alive(int((root / 'pids/second').read_text())))


if __name__ == '__main__':
    unittest.main()
