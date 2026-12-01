"""External process drives the mounted Group A2A interface over loopback HTTP."""
import json
from concurrent.futures import Future
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


def run(host, checks):
    url = host.call('group_open')['url']
    http = build_opener(ProxyHandler({}))

    def request(path, body=None, status=200):
        req = Request(url + '/' + path, data=None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type': 'application/json'})
        try:
            result = http.open(req, timeout=20)
        except HTTPError as exc:
            result = exc
        with result:
            payload = json.load(result)
            assert result.status == status, (path, result.status, payload)
            return payload

    def send(key, text, context=None, status=200):
        msg = {'messageId': key, 'role': 'ROLE_USER', 'parts': [{'text': text}]}
        if context is not None:
            msg['contextId'] = context
        return request('message:send', {'message': msg, 'configuration': {'blocking': False}}, status)

    def peer(action, **options):
        return host.call('group_peer', action=action, **options)

    def until(predicate, description):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if predicate(peer('tick')['executions']):
                return
        raise AssertionError(description)

    def complete(tid, count, nodes=('research', 'review')):
        for offset, node in enumerate(nodes, 1):
            until(lambda n: n == count + offset, (tid, node, 'not dispatched exactly once'))
            peer('finish', node=node)
        until(lambda _: request('tasks/' + tid)['status']['state'] == 'TASK_STATE_COMPLETED', tid)
        artifact, = request('tasks/' + tid)['artifacts']
        assert artifact['artifactId'] == nodes[-1] + '-answer', artifact
        assert [p['text'] for p in artifact['parts']] == ['answer-of-' + nodes[-1]], artifact
        peer('hold')

    request('agent-card.json')
    first = send('group-a', 'research')['task']
    sid, tid = first['contextId'], first['id']
    assert send('group-a', 'research')['task']['id'] == tid
    assert send('group-a', 'other', status=409)['error']['code'] == 'CONFLICT'
    assert send('group-b', 'follow up', sid, 409)['error']['code'] == 'CONTEXT_BUSY'
    # Subscribe before the first Worker tick. Assert the live stream and Get
    # agree on the final artifact, then require EOF after the terminal frame.
    sub = Request(url + '/tasks/' + tid + ':subscribe', data=b'{}',
                  headers={'Content-Type': 'application/json', 'Accept': 'text/event-stream'})
    def frames(response):
        for line in response:
            if line.startswith(b'data:'):
                yield json.loads(line[5:])
    first_frame, tail = Future(), Future()

    def receive():
        try:
            with http.open(sub, timeout=45) as response:
                updates = frames(response)
                first_frame.set_result(next(updates))
                tail.set_result(list(updates))
        except Exception as exc:
            (tail if first_frame.done() else first_frame).set_exception(exc)

    # A keepalive can reset an HTTP read timeout. Bound both waits from the
    # driving thread; on failure Host.close shuts down the child/listener.
    Thread(target=receive, daemon=True).start()
    assert first_frame.result(timeout=15)['task']['id'] == tid
    complete(tid, 0)
    until(lambda _: tail.done(), 'SSE did not finish')
    events = tail.result()
    states = [e['statusUpdate']['status']['state'] for e in events if 'statusUpdate' in e]
    assert states[-1] == 'TASK_STATE_COMPLETED' and 'TASK_STATE_WORKING' in states, events
    assert events[-1]['statusUpdate']['status']['state'] == 'TASK_STATE_COMPLETED'
    assert any(e.get('artifactUpdate', {}).get('artifact', {}).get('artifactId') == 'review-answer'
               for e in events), events
    revision = peer('publish_research_only')
    assert peer('publish_research_only') == revision, 'identical publication changed revision'

    second = send('group-b', 'follow up', sid)['task']
    assert second['contextId'] == sid and second['id'] != tid, second
    assert send('group-b', 'follow up', status=409)['error']['code'] == 'CONFLICT'
    complete(second['id'], 2)
    checks.append('group_http_two_rounds_idempotency_and_final_artifact')
    # Old context stayed pinned to research -> review. A new context sees only
    # the republished research node, through the very same HTTP endpoint.
    fresh = send('new-definition', 'only research')['task']
    assert fresh['contextId'] != sid
    complete(fresh['id'], 4, ('research',))
    checks.append('group_http_revision_pinning_and_live_sse')

    # Both submitted rows enter a frozen one-row-per-page cut. Advance them
    # before requesting page two: its full projection must still be submitted.
    waiting = [send(k, 'wait')['task']['id'] for k in ('group-c', 'group-d')]
    query = {'status': 'submitted', 'includeArtifacts': 'true', 'pageSize': 1}
    page = request('tasks?' + urlencode(query))
    assert page['totalSize'] == 2 and page['nextPageCursor'], page
    until(lambda n: n == 7 and all(request('tasks/' + t)['status']['state'] == 'TASK_STATE_WORKING'
                                  for t in waiting), 'both research nodes running')
    next_page = request('tasks?' + urlencode(dict(query, pageCursor=page['nextPageCursor'])))
    assert next_page['cut'] == page['cut'] and next_page['totalSize'] == 2, next_page
    assert {page['tasks'][0]['id'], next_page['tasks'][0]['id']} == set(waiting)
    assert next_page['tasks'][0]['status']['state'] == 'TASK_STATE_SUBMITTED', next_page
    checks.append('group_http_list_pinned_projection')

    victim = waiting[0]
    request('tasks/' + victim + ':cancel', {})
    peer('tick')
    assert request('tasks/' + victim)['status']['state'] == 'TASK_STATE_WORKING'
    peer('confirm_cancel')
    until(lambda _: request('tasks/' + victim)['status']['state'] == 'TASK_STATE_CANCELED', victim)
    peer('unpublish')
    request('agent-card.json', status=404)
    assert send('group-a', 'research')['task']['id'] == tid
    request('tasks/' + second['id'])
    assert send('never-accepted', 'new', status=403)['error']['code'] == 'PERMISSION_DENIED'
    checks.append('group_http_cancel_and_unpublished_replay')
