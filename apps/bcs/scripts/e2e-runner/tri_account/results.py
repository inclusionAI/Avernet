"""Extract only closed-set labels and counts from a single runner invocation."""
from __future__ import annotations

import json
import re
from pathlib import Path


def _object(text):
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _category(status, message, codes):
    if status == 'PASS':
        return 'pass'
    if status == 'BLOCKED_INVENTORIED':
        return 'inventory'
    if 'auth_dependency_unavailable' in message:
        return 'auth_dependency_unavailable'
    if 503 in codes:
        return 'service_unavailable'
    if re.search('preprod_(feature_gap|baseline_only)|full_story_not_executed|journey_seam_pending', message):
        return 'capability'
    if 401 in codes:
        return 'auth'
    if 403 in codes:
        return 'friend_precondition' if 'friend' in message else 'permission'
    for label, pattern in (
        ('artifact', 'binary|binaries|sha256'),
        ('contract', 'contract|source|frozen|drift|anchor|checksum|not admitted'),
        ('profile', 'profile|fixture|visibility'),
        ('capability', 'not_run|not_executed|not implemented|not inventoried|unsupported|probe.only|gap'),
        ('service_unavailable', 'unavailable|timed? ?out|connection refused'),
        ('auth', 'unauthorized|credential|authentication'),
        ('permission', 'forbidden|permission denied'),
        ('observation', 'observationerror|transporterror'),
    ):
        if re.search(pattern, message):
            return label
    return 'unknown'


def cleanup_unconfirmed(docs):
    # A zero exit code or a passing case step cannot certify disposal.
    verified = 'REGISTERED_BOTS_DELETED_404_VERIFIED'
    counts = set()
    for doc in docs:
        disposition = doc.get('resource_disposition')
        if disposition in ('UNKNOWN_OWNED_BOT_MUTATIONS', 'REGISTERED_TEMPORARY_BOT_RETAINED',
                           'REGISTERED_BOTS_CLEANUP_UNCONFIRMED'):
            return True
        if 'cleanup' not in doc:
            if disposition == verified:
                return True
            continue
        receipt = doc['cleanup']
        if not isinstance(receipt, dict) or receipt.get('status') != 'PASS':
            return True
        if (receipt.get('operation') != 'cleanup_registered_bots'
                or receipt.get('failure_phases') not in (None, [], ())):
            return True
        n = receipt.get('attempted_count')
        if (type(n) is not int or n < 0 or any(type(receipt.get(k)) is not int or receipt[k] != n
                                               for k in ('deleted_count', 'verified_count'))
                or receipt.get('disposition') != (verified if n else 'NOT_REQUIRED')
                or (n and disposition not in (None, verified))
                or (not n and disposition == verified)
                or type(receipt.get('failure_count', None if n else 0)) is not int
                or receipt.get('failure_count', 0) != 0):
            return True
        counts.add(n)
    return len(counts) > 1


def summarize_run(state_dir: Path, returncode: int, stdout: str, stderr: str) -> dict:
    # Profile, binding and child evidence files are NOT authoritative reports.
    streams = [_object(stdout), _object(stderr)]
    reports = []
    for path in sorted(state_dir.glob('*.json')):
        if path.is_symlink() or not path.name.endswith(('-run.json', '-report.json', 'state.json')):
            continue
        reports.append(_object(path.read_text(encoding='utf-8', errors='replace')))
    docs = [x for x in reports + streams if x]
    sources = [obj for d in docs for obj in (d, d.get('case'), d.get('execution'),
                                            d.get('preprod_blocker')) if isinstance(obj, dict)]
    rows = next((x['steps'] for x in sources if isinstance(x.get('steps'), list) and x['steps']), [])
    passed = sum(isinstance(x, dict) and x.get('status') == 'PASS' for x in rows)
    statuses = [d['status'] for d in docs if isinstance(d.get('status'), str)]
    if 'FAIL' in statuses:
        status = 'FAIL'
    elif 'BLOCKED_INVENTORIED' in statuses:
        status = 'BLOCKED_INVENTORIED'
    elif 'BLOCKED' in statuses or 'NOT_RUN' in statuses:
        status = 'BLOCKED'
    elif (returncode == 0 and statuses and all(s == 'PASS' for s in statuses)
          and all(x.get('status', 'PASS') == 'PASS' for x in sources)
          and passed == len(rows) and (not reports or all(reports))):
        status = 'PASS'
    else:
        status = 'ERROR'
    failed = [x for x in rows if isinstance(x, dict) and x.get('status') != 'PASS']
    message = ' '.join(str(x.get(k) or '') for x in sources + failed for k in (
        'reason', 'error', 'error_detail', 'error_type', 'reason_class', 'observed_status', 'http_status'))
    message += ' ' + ' '.join(t for t, obj in zip((stdout, stderr), streams) if not obj)
    message = message.lower()
    observed = {int(n) for n in re.findall(r'(?<![\w.])([45]\d\d)(?![\w.])', message)}
    for doc in docs:
        for probe in doc.get('probes') or []:
            code = probe.get('http_status') if isinstance(probe, dict) else None
            if type(code) is int and 400 <= code < 600:
                observed.add(code)
    codes = sorted(observed)
    if status == 'ERROR' or cleanup_unconfirmed(sources):
        return {'status': status if status in ('FAIL', 'ERROR') else 'BLOCKED', 'category': 'cleanup_unconfirmed',
                'effects_cleanup': 'unconfirmed', 'steps': len(rows), 'step_pass': passed, 'codes': codes}
    return {'status': status, 'category': _category(status, message, codes),
            'steps': len(rows), 'step_pass': passed, 'codes': codes}
