"""Real loopback A2A requests through the memory-only Worker companion."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import time
import urllib.request


def sse_frames(response):
    cursor = None
    frame = None
    for line in response:
        if line.startswith(b'id:'):
            cursor = line[3:].strip().decode()
        elif line.startswith(b'data:'):
            frame = json.loads(line[5:])
        elif not line.strip() and frame is not None:
            yield cursor, frame
            cursor = frame = None


def run(h, checks):
    url = h.call('gateway_listen')

    def rpc(method, params, endpoint=url, cursor=None):
        request = urllib.request.Request(
            endpoint, data=json.dumps({'jsonrpc': '2.0', 'id': 'gateway-rpc',
                                       'method': method, 'params': params}).encode(),
            headers={'Content-Type': 'application/json', 'A2A-Version': '1.0'})
        if cursor:
            request.add_header('Last-Event-ID', cursor)
        return urllib.request.urlopen(request, timeout=10)

    def result(method, params, endpoint=url):
        with rpc(method, params, endpoint) as response:
            return json.load(response)

    # Select one of this companion's explicitly configured shards without
    # creating abandoned tasks on an unowned shard.
    def message_id(label):
        for index in range(100):
            candidate = f'gateway-{label}-{index}'
            fields = ['sid', 'singlebox', 'bot:gateway-story', 'gateway-story', candidate]
            digest = hashlib.sha256(b''.join(len(x.encode()).to_bytes(8, 'big') + x.encode()
                                             for x in fields)).digest()
            if int.from_bytes(digest[:8], 'big') % 2 == 1:
                return candidate
        raise AssertionError('unable to select test shard')

    def params(identity, size=70000):
        return {'message': {'messageId': identity, 'role': 'ROLE_USER',
                            'parts': [{'data': {'mode': 'append', 'bytes': size}}]},
                'configuration': {'returnImmediately': True}}

    def submitted_task(reply):
        assert 'result' in reply, f'expected successful Gateway submission: {reply}'
        return reply['result']['task']['id']

    def current(tid):
        return result('GetTask', {'id': tid})['result']

    identity = message_id('retry')
    request = params(identity)
    before = h.call('tick')['runner_calls']
    # Admit, then discard the HTTP response body before retrying.
    response = rpc('SendMessage', request)
    response.close()
    time.sleep(0.01)  # distinct wall-clock initialization on a naive retry
    with ThreadPoolExecutor(max_workers=2) as pool:
        copies = list(pool.map(lambda _: result('SendMessage', request), range(2)))
    tid = submitted_task(copies[0])
    assert submitted_task(copies[1]) == tid
    assert 'error' in result('SendMessage', params(identity, 70001))
    h.until(lambda: current(tid)['status']['state'] == 'TASK_STATE_COMPLETED',
            'Gateway-created task failed to finish')
    task = current(tid)
    text = task['artifacts'][0]['parts'][0]['text']
    assert text == 'x' * 70000
    assert result('SendMessage', request)['result']['task']['id'] == tid
    assert h.call('tick')['runner_calls'] == before + 1
    checks.append('gateway_http_retry_conflict_once')

    # Fresh concurrent first requests must also converge to the same task.
    race = params(message_id('race'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        copies = list(pool.map(lambda _: result('SendMessage', race), range(2)))
    race_tid = submitted_task(copies[0])
    assert submitted_task(copies[1]) == race_tid
    h.until(lambda: current(race_tid)['status']['state'] == 'TASK_STATE_COMPLETED',
            'concurrent Gateway task failed to finish')
    assert h.call('tick')['runner_calls'] == before + 2
    checks.append('gateway_http_concurrent_first_request')

    stream_request = params(message_id('stream'))
    stream_request.pop('configuration')

    def read_stream():
        with rpc('SendStreamingMessage', stream_request) as response:
            return [frame for _, frame in sse_frames(response)]

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(read_stream)
        deadline = time.monotonic() + 30
        while not reading.done() and time.monotonic() < deadline:
            h.call('tick', count=5)
        frames = reading.result(timeout=10)
    stream_tid = frames[0]['result']['task']['id']
    for frame in frames:
        assert 'error' not in frame, frame
    updates = [frame['result']['artifactUpdate'] for frame in frames if 'artifactUpdate' in frame['result']]
    assert len(updates) == 1
    assert updates[0]['append'] is False and updates[0]['lastChunk'] is True
    artifact = updates[0]['artifact']
    task = current(stream_tid)
    assert artifact['parts'] == [{'text': 'x' * 70000}]
    assert task['artifacts'][0]['artifactId'] == artifact['artifactId']
    assert task['artifacts'][0]['parts'] == artifact['parts']
    assert h.call('tick')['runner_calls'] == before + 3
    checks.append('gateway_http_sse_get_task_consistency')

    def wait_for_follow(active):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            stats = h.call('gateway_follow_stats')
            assert stats['failures'] == stats['gaps'] == stats['rejected'] == 0, stats
            if stats['active'] == active and (not active or stats['empty'] > 0):
                return
            time.sleep(0.01)
        raise AssertionError(f'expected {active} active blocking followers, last stats {stats}')

    second = h.call('gateway_listen')
    assert h.call('gateway_follow_stats')['active'] == 0
    task = result('SendMessage', params(message_id('blocking')))['result']['task']
    target = {'id': task['id']}
    h.call('trace_gateway_reads', sid=task['contextId'], start=True)
    with rpc('SubscribeToTask', target) as original:
        cursor, snapshot = next(sse_frames(original))
        assert cursor and snapshot['result']['task']['id'] == task['id']
        wait_for_follow(1)
        assert h.call('trace_gateway_reads', sid=task['contextId']) > 0
        with rpc('SubscribeToTask', target, second, cursor) as refused:
            ((_, error_frame),) = list(sse_frames(refused))
        error = error_frame['error']
        assert error['code'] == -32603, error
        assert any(detail.get('code') == 'follow_capacity' and detail.get('retryable') is True
                   for detail in error['data']), error
        stats = h.call('gateway_follow_stats')
        assert stats['active'] == stats['rejected'] == 1, stats
        assert result('GetTask', target, second)['result']['id'] == task['id']
    wait_for_follow(0)
    with rpc('SubscribeToTask', target, second, cursor) as resumed:
        wait_for_follow(1)
        h.until(lambda: current(task['id'])['status']['state'] == 'TASK_STATE_COMPLETED',
                'resumed Gateway task failed to finish')
        events = list(sse_frames(resumed))
    cursors = [position for position, _ in events]
    assert all(cursors) and cursor not in cursors and len(cursors) == len(set(cursors))
    results = [frame['result'] for _, frame in events]
    assert all('task' not in item for item in results)
    assert results[-1]['statusUpdate']['status']['state'] == 'TASK_STATE_COMPLETED'
    updates = [item['artifactUpdate'] for item in results if 'artifactUpdate' in item]
    assert len(updates) == 1 and updates[0]['taskId'] == task['id']
    artifact = updates[0]['artifact']
    assert artifact['parts'] == [{'text': 'x' * 70000}]
    assert artifact == result('GetTask', target, second)['result']['artifacts'][0]
    stats = h.call('gateway_follow_stats')
    assert stats['active'] == stats['failures'] == stats['gaps'] == stats['rejected'] == 0, stats
    assert 0 < stats['pages'] <= stats['entries'] == len(events), stats
    checks.append('gateway_blocking_follow_shared_capacity')
