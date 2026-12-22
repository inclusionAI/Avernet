"""Only bounded GETs after the batch-level Human Cookie refresh; no redirects, authorization or fixture changes."""
from __future__ import annotations

import json
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPSHandler, Request, build_opener

from bcs_e2e.transport import NoRedirect, tls_context
from .bindings import FIXED, FRESH, require


def _get(opener, url, headers):
    try:
        try:
            response = opener.open(Request(url, headers=headers), timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            code = response.code
            raw = response.read(1_048_577)
        if len(raw) > 1_048_576:
            return code, {}
        try:
            doc = json.loads(raw)
        except ValueError:
            return code, {}
        return code, doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, EOFError, HTTPException):
        return 0, {}


def friend_connections_view(doc):
    """Normalize either reviewed native envelope of the friend-connections list leg.

    The Gateway serves the public-v1 route with a ``code=20000`` envelope, while
    the station face answers the same route family with the legacy ``success``
    shape; both envelopes are frozen by the native Edge read contracts
    (``ReadClient`` unwrap plus ``RemoteEdgeReadAdapter`` page checks, and the
    owned Singlebox adapter). Parsing stays strict, bounded and de-identified:
    only field names and types are inspected, payload values never leak. Any
    drift returns None so the caller keeps the fail-closed category. The view
    carries the bounded pagination fields and the reviewed envelope name.
    """
    if not isinstance(doc, dict):
        return None
    if (type(doc.get('code')) is int and doc.get('code') == 20000
            and isinstance(doc.get('message'), str)
            and isinstance(doc.get('request_id'), str) and doc.get('request_id')):
        envelope = 'public-v1'
        if 'data' not in doc:
            return None
    elif doc.get('success') is True:
        envelope = 'station-success'
    else:
        return None
    data = doc.get('data')
    if not isinstance(data, dict):
        return None
    items = data.get('items')
    if not isinstance(items, list) or len(items) > 100:
        return None
    page = data.get('page')
    if envelope == 'public-v1':
        if type(page) is not int or page != 1:
            return None
    elif page is not None and type(page) is not int:
        return None
    total = data.get('total')
    if type(total) is not int or total < 0 or total < len(items):
        return None
    page_size = data.get('page_size')
    if page_size is not None and (type(page_size) is not int
                                  or not 0 <= page_size <= 100
                                  or page_size < len(items)):
        return None
    return {'items': items, 'page': page, 'page_size': page_size,
            'total': total, 'envelope': envelope}


def _collaboration_success(doc):
    """Boolean form of the reviewed shape check; values are never retained."""
    return friend_connections_view(doc) is not None


def _peer_ids(get, base, headers, bot_id, pending=False):
    route = '/openapi/v1/collaboration/friend-connections'
    params = dict(actor_type='bot', actor_id=bot_id, page=1, page_size=100)
    if pending:
        route += '/requests'
        params.update(direction='all', status='pending')
    else:
        params.update(target_type='bot')
    code, doc = get(base + route + '?' + urlencode(params), headers)
    return peer_ids(doc, pending=pending) if code == 200 else None


def peer_ids(doc, *, pending):
    page = friend_connections_view(doc)
    if not page or len(page['items']) != page['total']:
        return None
    ids = []
    for row in page['items']:
        if not isinstance(row, dict):
            return None
        if pending:
            value = row.get('request_id')
            if row.get('status') != 'pending':
                return None
        else:
            actor = row.get('actor')
            if not isinstance(actor, dict) or actor.get('type') != 'bot':
                return None
            value = actor.get('id')
        if not isinstance(value, str) or not value:
            return None
        ids.append(value)
    return tuple(sorted(ids))


def fixed_diff(before, after):
    """Keep raw peer identities in memory; publish aliases and changed dimensions only."""
    changed, unverified = {}, []
    for names in FIXED.values():
        for name in names:
            first, last = before.get(name, {}), after.get(name, {})
            fields = ('visibility', 'legacy_friends', 'connections', 'pending')
            if any(first.get(k) is None or last.get(k) is None for k in fields):
                unverified.append(name)
            differences = [k for k in fields if first.get(k) != last.get(k)]
            if differences:
                changed[name] = differences
    return {'status': 'BLOCKED' if changed or unverified else 'PASS',
            'changed': changed, 'unverified': unverified}


def probe(profile, accounts, actors, get=None, *, fixed=None):
    if get is None:
        opener = build_opener(HTTPSHandler(context=tls_context()), NoRedirect())
        def get(url, headers):
            return _get(opener, url, headers)
    env = profile['environment']
    base = env['bcs_origin'].rstrip('/')
    browser = env['browser_origin'].rstrip('/')
    legacy, api = {}, {}
    for key, names in FIXED.items():
        human = {'Accept': 'application/json', 'Cookie': accounts[key]['cookie'],
                 'Origin': browser, 'Referer': browser + '/'}
        for name in names:
            bot = actors[name]
            url = base + '/bots/' + quote(bot['bot_id'], safe='')
            headers = {**human, 'Authorization': 'Bearer ' + bot['token']}
            vc, vis = get(url + '/visibility', headers)
            fc, friends = get(url + '/friends', headers)
            obj, items = vis.get('data'), friends.get('data')
            visibility = None
            if (vc == 200 and vis.get('success') is True and isinstance(obj, dict)
                    and obj.get('bot_uuid') in (bot['bot_id'], bot['bot_id'].split(':')[0])
                    and obj.get('visibility') in ('public', 'private', 'protected')):
                visibility = obj['visibility']
            known = (fc == 200 and friends.get('success') is True and isinstance(items, list)
                     and all(isinstance(x, dict) and isinstance(x.get('bot_uuid'), str)
                             and x['bot_uuid'] for x in items))
            links = []
            if known:
                ids = {x['bot_uuid'] for x in items}
                links = [alias for alias, peer in actors.items() if peer['bot_id'] in ids
                         or peer['bot_id'].split(':')[0] in ids]
            if fixed is not None:
                fixed[name] = dict(visibility=visibility,
                                   legacy_friends=tuple(sorted(x['bot_uuid'] for x in items)) if known else None,
                                   connections=_peer_ids(get, base, human, bot['bot_id']),
                                   pending=_peer_ids(get, base, human, bot['bot_id'], pending=True))
            legacy[name] = {'visibility': visibility, 'friends': links if known else None,
                            'count': len(items) if known else None, 'codes': [vc, fc]}
        query = urlencode(dict(actor_type='bot', actor_id=actors[names[0]]['bot_id'],
                               target_type='bot', page=1, page_size=100))
        code, doc = get(base + '/openapi/v1/collaboration/friend-connections?' + query, human)
        view = friend_connections_view(doc) if code == 200 else None
        data = doc.get('data')
        if code == 503 and isinstance(data, dict) and data.get('error_code') == 'auth_dependency_unavailable':
            category = 'auth_dependency_unavailable'
        elif code in (401, 403):
            category = 'auth_or_permission'
        elif view is not None:
            category = 'ok'
        else:
            category = 'service_unavailable' if code == 0 or code >= 500 else 'unexpected_response'
        api[key] = {'code': code, 'category': category,
                    'envelope': view['envelope'] if view else None}
    return {'legacy': legacy, 'collaboration': api}


# Only previously reviewed probe, inventory and read legs are exempt from the v1 gate.
PROBES = frozenset('''dual-edge-read-run dual-network-read-run dual-structured-templates-run
    dual-feature-gap-run dual-provider-publishes-run dual-provider-subbots-run dual-provider-owner-run
    dual-authority-run dual-fixed-loop-run dual-draft-group-run dual-nested-fixed-loop-run
    dual-result-queue-run dual-session-owner-run dual-workspace-field-run dual-service-policy-density-run dual-slow-judge-run'''.split())


def gate(spec, group, data, checks):
    legacy = checks['legacy']
    roles = group['roles']
    fresh = group['label'] == FRESH
    key = 'C' if fresh else 'A'
    api = checks['collaboration'][key]['category']
    if spec.cmd == 'dual-network-register-run':
        return 'registration_retains_bot'
    if spec.receiver:
        return 'external_receiver_and_signing_key'
    for name in set(roles.values()) - {'c_temp'}:
        if legacy[name]['visibility'] is None or legacy[name]['friends'] is None:
            return 'legacy_unverified'
    if fresh:
        if api != 'ok':
            return api
        if 'c_temp' not in legacy:
            return 'fresh_bot_required'
        require(legacy['c_temp']['count'] == 0 and legacy['c_temp']['visibility'] == 'protected',
                'fresh_bot_baseline')
    if spec.cmd in {'dual-collaboration-team-run', 'dual-group-context-run'}:
        needed = {'engineering', 'qa'} if spec.cmd == 'dual-collaboration-team-run' else {'engineering'}
        if any(roles[r] not in legacy[roles['driver']]['friends'] for r in needed):
            return 'friend_precondition'
    for role, target in data.get('actors', {}).items():
        if 'visibility' in target and target['visibility'] != legacy[roles[role]]['visibility']:
            return 'visibility_precondition'
    if spec.cmd == 'dual-operator-cli-run':
        return 'fixed_fixture_mutation'
    if spec.cmd not in PROBES and spec.cmd != 'dual-draft-delivery-run' and api != 'ok':
        return api
    return None
