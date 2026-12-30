"""Drive the distributed Direct Gateway, Worker and Connector over loopback A2A."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import urllib.request


DEDUP = 'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/message-dedup/v1.md'
THINKING = 'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/thinking/v1.md'
HITL = 'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/hitl/v1.md'
TOOLS_V2 = 'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/tools/v2.md'


def registry_yaml(url):
    return f"""agents:
  - provider_bot_ref: analyst-yaml
    bearer_env: STORY_ANALYST_TOKEN
    agent_card:
      name: Analyst
      description: Direct Worker story
      version: 1.0.0
      supportedInterfaces:
        - protocolBinding: JSONRPC
          protocolVersion: "1.0"
          url: "{url}"
      capabilities:
        streaming: true
        extensions:
          - uri: {DEDUP}
          - uri: {TOOLS_V2}
          - uri: {THINKING}
          - uri: {HITL}
          - uri: https://example.org/optional
      defaultInputModes: [text/plain]
      defaultOutputModes: [text/plain]
      skills: []
      securitySchemes:
        auth:
          httpAuthSecurityScheme:
            scheme: bearer
      securityRequirements:
        - schemes:
            auth:
              list: []
"""


def tool_message(phase):
    record = {'toolCallId': 'lookup', 'phase': phase, 'name': 'search'}
    if phase == 'result':
        record['result'] = {'content': [{'type': 'text', 'text': 'found'}]}
    return {'messageId': phase, 'role': 'ROLE_AGENT', 'extensions': [TOOLS_V2], 'parts': [{'data': record}]}


class Agent(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def context_for(self, message, remote):
        # Keep the wire identity separate from the context the agent assigns.
        # A missing field is significant: an empty string or JSON null is invalid.
        text = message['parts'][0].get('text', 'resolution')
        supplied = message.get('contextId')
        if 'contextId' in message:
            assert isinstance(supplied, str) and supplied, message
        self.server.calls.append((text, supplied, remote))
        return supplied or 'agent/' + remote

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        method = request['method']
        reply_id = request['id']

        def result(value):
            return json.dumps({'jsonrpc': '2.0', 'id': reply_id, 'result': value}).encode()

        params = request['params']
        if params.get('id') == 'remote-reconnect' or (
                method == 'SendStreamingMessage' and params['message']['parts'][0].get('text') == 'reconnect'):
            self.reconnect(method, params, result)
            return

        if method != 'SendStreamingMessage' and str(params.get('id', '')).startswith('remote-lost-'):
            self.lost(method, params['id'], reply_id)
            return

        if method == 'CancelTask':
            remote = request['params']['id']
            task = self.server.tasks[remote]
            task['cancel'].set()
            data = result({'id': remote, 'contextId': task['context'],
                           'status': {'state': 'TASK_STATE_CANCELED'}})
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(data)
            return

        if method in ('SendMessage', 'GetTask'):
            self.unary(request, result)
            return
        if method != 'SendStreamingMessage':
            self.send_error(400, f'Unexpected agent method: {method}')
            return
        msg = request['params']['message']
        text = msg['parts'][0].get('text', 'resolution')
        if text == 'resolution':
            assert msg['taskId'] in ('remote-structured', 'remote-recover')
            assert msg['extensions'] == [HITL]
            assert msg['parts'] == resolutions()
        remote = msg.get('taskId', 'remote-' + text)
        context = self.context_for(msg, remote)
        task = self.server.tasks.setdefault(remote, {'context': context, 'cancel': threading.Event()})
        self.server.headers_by_text[text] = (
            self.headers.get('Authorization'), self.headers.get('A2A-Extensions'))
        if text == 'lost-start-reply':
            # The agent received the request, but no acceptance reaches the Connector.
            # Release the reply only after the story crosses the durable send deadline.
            self.server.start_received.set()
            self.server.release_reply.wait(30)
            self.send_error(503)
            return
        if text == 'resolution' and remote == 'remote-recover':
            task['attempts'] += 1
            # A rejected HTTP handshake is definitive. A successful handshake
            # followed by EOF leaves delivery uncertain until a new task read.
            if task['attempts'] == 1:
                self.send_error(422)
                return
            text = 'empty-stream'
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        if text == 'empty-stream':
            # The stream closes before any event: the outcome stays unknown.
            return
        if text == 'first-error':
            error = {'jsonrpc': '2.0', 'id': reply_id, 'error': {'code': -32603, 'message': 'internal'}}
            self.wfile.write(b'data: ' + json.dumps(error).encode() + b'\n\n')
            return

        def event(value):
            self.wfile.write(b'data: ' + result(value) + b'\n\n')
            self.wfile.flush()

        # The configured agent first reports its context in a status-only frame.
        initial = '' if text == 'configured' else context
        event({'task': {'id': remote, 'contextId': initial, 'status': {'state': 'TASK_STATE_WORKING'}}})
        if text in ('structured', 'recover'):
            assert HITL in self.headers['A2A-Extensions'].split(',')
            wait = {'messageId': 'original-wait', 'role': 'ROLE_AGENT', 'extensions': [HITL], 'parts': [
                {'data': {'phase': 'requested', 'kind': 'ask_user', 'interactionId': 'ask',
                          'questions': [{'questionId': 'choice', 'question': 'Choose'}]}},
                {'data': {'phase': 'requested', 'kind': 'mode_switch', 'interactionId': 'switch',
                          'options': [{'decision': 'stay', 'label': 'Stay'}]}}, {'text': 'fallback'}]}
            task.update(wait=wait, attempts=0, uncertain_reads=0)
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_INPUT_REQUIRED', 'message': wait}}})
            task['cancel'].wait(45)
            return
        if text == 'resolution':
            task['cancel'].set()
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_COMPLETED', 'message': {
                       'messageId': 'resolved', 'role': 'ROLE_AGENT', 'parts': [{'text': 'Finished'}]}}}})
            return
        if text == 'configured':
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_WORKING'}}})
        if text.startswith('lost-'):
            # The stream breaks, and the agent then forgets the task (`lost`).
            return
        if text in ('terminal-tool', 'polled-tool'):
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_WORKING', 'message': tool_message('start')}}})
            if text == 'terminal-tool':
                event({'statusUpdate': {'taskId': remote, 'contextId': context,
                       'status': {'state': 'TASK_STATE_COMPLETED', 'message': tool_message('result')}}})
            return
        if text in ('question', 'stop'):
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_INPUT_REQUIRED', 'message': {
                       'messageId': 'prompt', 'role': 'ROLE_AGENT', 'parts': [{'text': 'Continue?'}]}}}})
            task['cancel'].wait(45)
            return
        if text == 'yes':
            task['cancel'].set()
        if text == 'loss-held':
            # Keep the pre-loss held call open until the story verifies
            # membership loss stops new retry claims, then complete cleanly.
            self.server.loss_held_started.set()
            self.server.loss_held_release.wait(30)
            event({'artifactUpdate': {'taskId': remote, 'contextId': context, 'append': False,
                   'lastChunk': True,
                   'artifact': {'artifactId': 'answer', 'parts': [{'text': 'loss-held!'}]}}})
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_COMPLETED'}}})
            return
        if text == 'mixed':
            parts = mixed_parts()
            for index, part in enumerate(parts):
                event({'artifactUpdate': {'taskId': remote, 'contextId': context, 'append': index != 0,
                       'lastChunk': index == len(parts) - 1,
                       'artifact': {'artifactId': 'answer', 'parts': [part]}}})
            event({'statusUpdate': {'taskId': remote, 'contextId': context,
                   'status': {'state': 'TASK_STATE_COMPLETED', 'message': {
                       'messageId': 'done', 'role': 'ROLE_AGENT', 'parts': [{'text': 'Done'}]}}}})
            return
        for fragment, append, last in [('draft', False, False), (text, False, False), ('!', True, True)]:
            event({'artifactUpdate': {'taskId': remote, 'contextId': context, 'append': append,
                   'lastChunk': last,
                   'artifact': {'artifactId': 'answer', 'parts': [{'text': fragment}]}}})
        event({'statusUpdate': {'taskId': remote, 'contextId': context,
                                'status': {'state': 'TASK_STATE_COMPLETED'}}})


    def lost(self, method, remote, reply_id):
        """The agent accepted the task and no longer has it. Each task says so
        on a different call: the task read, or the stream a subscribe opened."""
        self.server.lost_methods.setdefault(remote, []).append(method)
        gone = json.dumps({'jsonrpc': '2.0', 'id': reply_id,
                           'error': {'code': -32001, 'message': 'task not found'}}).encode()
        if method == 'GetTask' and remote == 'remote-lost-stream':
            # The read fails without an agent answer: no proof either way.
            self.send_error(503)
            return
        stream = method == 'SubscribeToTask'
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream' if stream else 'application/json')
        if not stream:
            self.send_header('Content-Length', str(len(gone)))
        self.end_headers()
        self.wfile.write(b'data: ' + gone + b'\n\n' if stream else gone)

    def reconnect(self, method, params, result):
        remote = 'remote-reconnect'
        if method == 'SendStreamingMessage':
            self.server.tasks[remote] = {'context': self.context_for(params['message'], remote),
                                         'cancel': threading.Event()}
        context = self.server.tasks[remote]['context']
        self.server.reconnect_methods.append(method)
        answer = {'artifactId': 'answer', 'parts': [{'text': '你好'}]}
        receipt = {'artifactId': 'receipt', 'parts': [{'data': {'count': 2}}]}
        snapshot = {'id': remote, 'contextId': context, 'status': {'state': 'TASK_STATE_WORKING'}}
        if method != 'SendStreamingMessage':
            snapshot['artifacts'] = [answer, receipt]
        if method == 'GetTask':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(result(snapshot))
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()

        def emit(value):
            self.wfile.write(b'data: ' + result(value) + b'\n\n')
            self.wfile.flush()

        identity = {'taskId': remote, 'contextId': context}
        emit({'task': snapshot})
        for phase, fields in [('start', {'args': {}}), ('result', {'isError': False, 'result': {'content': []}})]:
            tool = {'toolCallId': 'call', 'name': 'lookup', 'phase': phase, **fields}
            message = {'messageId': phase, 'role': 'ROLE_AGENT', 'extensions': [TOOLS_V2],
                       'parts': [{'data': tool}]}
            emit({'statusUpdate': {**identity, 'status': {'state': 'TASK_STATE_WORKING', 'message': message}}})
        if method == 'SendStreamingMessage':
            progress = {'messageId': 'progress', 'role': 'ROLE_AGENT', 'parts': [{'text': 'Preparing the reply'}]}
            emit({'statusUpdate': {**identity, 'status': {'state': 'TASK_STATE_WORKING', 'message': progress}}})
            for phase, fields in [('delta', {'text': 'synthetic'}), ('end', {})]:
                thought = {'messageId': phase, 'role': 'ROLE_AGENT', 'extensions': [THINKING], 'parts': [
                    {'data': {'thinkingId': 'think', 'phase': phase, **fields}}]}
                emit({'statusUpdate': {**identity, 'status': {'state': 'TASK_STATE_WORKING', 'message': thought}}})
            for index, text in enumerate('你好'):
                emit({'artifactUpdate': {**identity, 'append': index == 1, 'lastChunk': index == 1,
                      'artifact': {'artifactId': 'answer', 'parts': [{'text': text}]}}})
            return
        emit({'artifactUpdate': {**identity, 'append': False, 'lastChunk': True, 'artifact': answer}})
        emit({'statusUpdate': {**identity, 'status': {'state': 'TASK_STATE_COMPLETED'}}})

    def unary(self, request, result):
        """The agent declared without streaming: one answer per SendMessage,
        then the Connector follows the task with GetTask."""
        params = request['params']
        if request['method'] == 'GetTask' and params['id'] == 'remote-polled-tool':
            remote = params['id']
            value = {'id': remote, 'contextId': self.server.tasks[remote]['context'],
                     'status': {'state': 'TASK_STATE_COMPLETED', 'message': tool_message('result')}}
        elif request['method'] == 'GetTask' and params['id'] == 'remote-recover':
            task = self.server.tasks[params['id']]
            if task['attempts'] >= 2:
                task['uncertain_reads'] += 1
            message = task['wait'] if task['uncertain_reads'] < 2 else {
                'messageId': 'next-question', 'role': 'ROLE_AGENT', 'parts': [{'text': 'Next?'}]}
            value = {'id': params['id'], 'contextId': task['context'],
                     'status': {'state': 'TASK_STATE_INPUT_REQUIRED', 'message': message}}
        elif request['method'] == 'GetTask' and params['id'] == 'unary-lost-poll':
            self.lost('GetTask', params['id'], request['id'])
            return
        elif request['method'] == 'GetTask':
            remote = params['id']
            context = self.server.unary[remote]
            value = {'id': remote, 'contextId': context, 'status': {'state': 'TASK_STATE_COMPLETED'},
                     'artifacts': [{'artifactId': 'answer', 'parts': [{'text': remote + '!'}]}]}
        else:
            msg = params['message']
            text = msg['parts'][0]['text']
            context = self.context_for(msg, 'unary-' + text)
            assert params['configuration'].get('returnImmediately') is True, params
            if text in ('unary-message', 'unary-bind', 'unary-conflict'):
                value = {'message': {'messageId': 'direct-reply', 'role': 'ROLE_AGENT',
                                     'parts': [{'text': 'unary-message!'}]}}
                if text == 'unary-bind':
                    value['message']['contextId'] = context
                elif text == 'unary-conflict':
                    value['message']['contextId'] = 'unrelated-context'
            else:
                self.server.unary['unary-' + text] = context
                value = {'task': {'id': 'unary-' + text, 'contextId': context,
                                  'status': {'state': 'TASK_STATE_WORKING'}}}
        data = result(value)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def resolutions():
    return [{'data': {'phase': 'resolve', 'interactionId': 'switch', 'kind': 'mode_switch', 'decision': 'stay'}},
            {'data': {'phase': 'resolve', 'interactionId': 'ask', 'kind': 'ask_user', 'action': 'cancel'}}]


def mixed_parts():
    return [{'url': 'https://example.com/report.pdf', 'mediaType': 'application/pdf',
             'metadata': {'label': 'report'}},
            {'data': {'large': 'x' * 70_000}}, {'text': 'caption', 'metadata': {'language': 'en'}}]


def reconnect_story(host, url):
    def stream():
        request = {'jsonrpc': '2.0', 'id': 'reconnect', 'method': 'SendStreamingMessage',
                   'params': {'message': {'messageId': 'reconnect', 'role': 'ROLE_USER',
                                          'parts': [{'text': 'reconnect'}]}}}
        headers = {'Content-Type': 'application/json', 'A2A-Version': '1.0'}
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(request).encode(), headers), timeout=30) as response:
            return [json.loads(line[5:])['result'] for line in response if line.startswith(b'data:')]

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(stream)
        host.until(reading.done, 'reconnected stream did not finish')
        frames = reading.result()
    assert frames[-1]['statusUpdate']['status']['state'] == 'TASK_STATE_COMPLETED', frames
    updates = [frame['artifactUpdate'] for frame in frames if 'artifactUpdate' in frame]
    text = [update for update in updates if 'text' in update['artifact']['parts'][0]]
    assert [(update['artifact']['parts'][0]['text'], update['append'], update['lastChunk'])
            for update in text] == [('你', False, False), ('好', True, True)], updates
    assert text[0]['artifact']['artifactId'] == text[1]['artifact']['artifactId']
    assert {u['artifact']['artifactId'] for u in updates} == {'answer', 'receipt'}
    messages = [f['statusUpdate']['status']['message'] for f in frames
                if 'message' in f.get('statusUpdate', {}).get('status', {})]
    assert [m['messageId'] for m in messages] == ['progress']
    assert messages[0]['parts'] == [{'text': 'Preparing the reply'}]
    # The standalone HTTP caller has not requested extensions. Check the
    # authorized application stream separately for exact observation order.
    observations = host.call('direct_protocol', tid=frames[0]['task']['id'], observations=True)
    assert observations == [[TOOLS_V2, 'start', 'call', None], [TOOLS_V2, 'result', 'call', None],
                            [THINKING, 'delta', None, 'think'], [THINKING, 'end', None, 'think']], observations
    receipts = [update for update in updates if update['artifact']['parts'] == [{'data': {'count': 2}}]]
    assert receipts[0]['lastChunk'] is False and receipts[-1]['lastChunk'] is True, updates
    return frames[0]['task']['id']


def run(host, checks):
    agent = ThreadingHTTPServer(('127.0.0.1', 0), Agent)
    agent.tasks, agent.calls, agent.unary = {}, [], {}
    agent.reconnect_methods = []
    agent.lost_methods = {}
    agent.headers_by_text = {}
    agent.start_received, agent.release_reply = threading.Event(), threading.Event()
    agent.loss_held_started, agent.loss_held_release = threading.Event(), threading.Event()
    thread = threading.Thread(target=agent.serve_forever, daemon=True)
    thread.start()
    try:
        agent_url = f'http://127.0.0.1:{agent.server_port}/rpc'
        host.call('direct_listen', agent_url=agent_url, registry_yaml=registry_yaml('http://10.0.0.1/rpc'),
                  error='agent_card interface address is not allowed')
        url = host.call('direct_listen', agent_url=agent_url, registry_yaml=registry_yaml(agent_url))

        def rpc(method, params, target_url=url):
            data = json.dumps({'jsonrpc': '2.0', 'id': 'story', 'method': method, 'params': params}).encode()
            with urllib.request.urlopen(urllib.request.Request(target_url, data=data, headers={
                    'Content-Type': 'application/json', 'A2A-Version': '1.0'}), timeout=30) as response:
                return json.load(response)

        def send(text, sid=None, tid=None, target_url=url):
            message = {'messageId': text, 'role': 'ROLE_USER', 'parts': [{'text': text}]}
            if sid:
                message['contextId'] = sid
            if tid:
                message['taskId'] = tid
            return rpc('SendMessage', {'message': message, 'configuration': {'returnImmediately': True}},
                       target_url)

        def wait(tid, state, target_url=url):
            def inspect():
                nonlocal current
                current = rpc('GetTask', {'id': tid}, target_url)
                assert 'result' in current, current
                current = current['result']
                if state != 'TASK_STATE_FAILED':
                    assert current['status']['state'] != 'TASK_STATE_FAILED', current
                return current['status']['state'] == state
            current = None
            host.until(inspect, f'{tid} never reached {state}')
            return current

        base = url.rsplit('/', 1)[0]
        missing = base + '/missing-agent'
        assert 'error' in send('denied', target_url=missing)
        assert not agent.calls
        first = send('hello')['result']['task']
        sid = first['contextId']
        completed = wait(first['id'], 'TASK_STATE_COMPLETED')
        assert agent.calls == [('hello', None, 'remote-hello')], agent.calls
        assigned = agent.tasks['remote-hello']['context']
        assert completed['contextId'] == sid != assigned, completed
        assert completed['artifacts'][0]['parts'] == [{'text': 'hello!'}], completed
        tid = send('question', sid)['result']['task']['id']
        waiting = wait(tid, 'TASK_STATE_INPUT_REQUIRED')
        assert waiting['status']['message']['parts'][0]['text'] == 'Continue?', waiting
        assert send('yes', sid, tid)['result']['task']['id'] == tid
        assert wait(tid, 'TASK_STATE_COMPLETED')['artifacts'][0]['parts'] == [{'text': 'yes!'}]
        assert [row[2] for row in agent.calls] == ['remote-hello', 'remote-question', 'remote-question']
        checks.append('direct_admission_stream_and_reply')

        tid = send('stop', sid)['result']['task']['id']
        wait(tid, 'TASK_STATE_INPUT_REQUIRED')
        with ThreadPoolExecutor(max_workers=1) as pool:
            canceled = pool.submit(rpc, 'CancelTask', {'id': tid})
            host.until(canceled.done, 'Gateway did not confirm local cancellation')
            assert canceled.result()['result']['status']['state'] == 'TASK_STATE_CANCELED'
        next_tid = send('again', sid)['result']['task']['id']
        assert wait(next_tid, 'TASK_STATE_COMPLETED')['artifacts'][0]['parts'] == [{'text': 'again!'}]
        assert agent.tasks['remote-stop']['cancel'].is_set()
        assert all(context == assigned for _, context, _ in agent.calls[1:]), agent.calls
        checks.append('direct_confirmed_cancel_preserves_context')
        mixed_tid = send('mixed', sid)['result']['task']['id']
        mixed = wait(mixed_tid, 'TASK_STATE_COMPLETED')
        assert mixed['artifacts'] == [{'artifactId': 'answer', 'parts': mixed_parts()}]
        assert mixed['status']['message']['messageId'] == 'done'
        checks.append('direct_mixed_parts_survive_blob_and_final_status')
        configured = base + '/analyst-yaml'
        configured_task = send('configured', target_url=configured)['result']['task']
        assert wait(configured_task['id'], 'TASK_STATE_COMPLETED', configured)
        assert agent.headers_by_text['configured'] == ('Bearer dummy', f'{DEDUP},{TOOLS_V2},{THINKING}')
        for text in ('terminal-tool', 'polled-tool'):
            tool_tid = send(text, target_url=configured)['result']['task']['id']
            finished = wait(tool_tid, 'TASK_STATE_COMPLETED', configured)
            assert not finished.get('artifacts') and 'message' not in finished['status']
            observations = host.call('direct_protocol', tid=tool_tid, observations=True)
            assert observations == [[TOOLS_V2, phase, 'lookup', None] for phase in ('start', 'result')], observations
        checks.append('direct_terminal_tool_result_in_status_and_query')
        replayed_tid = reconnect_story(host, configured)
        assert agent.reconnect_methods == ['SendStreamingMessage', 'GetTask', 'SubscribeToTask'], agent.reconnect_methods
        recovered = wait(replayed_tid, 'TASK_STATE_COMPLETED', configured)
        assert recovered['artifacts'] == [{'artifactId': 'answer', 'parts': [{'text': '你好'}]},
                                          {'artifactId': 'receipt', 'parts': [{'data': {'count': 2}}]}]
        assert 'message' not in recovered['status']
        checks.append('direct_reconnect_preserves_completed_output_and_tools')
        batch = host.call('direct_protocol', id='start-batch', content={
            'role': 'ROLE_USER', 'parts': [{'text': 'structured'}], 'requestHitl': True})
        waiting = wait(batch['tid'], 'TASK_STATE_INPUT_REQUIRED', configured)
        assert 'message' not in waiting['status'], 'plain HTTP listener exposed controls'
        host.call('direct_protocol', **batch, id='partial', error='wrong_hitl_batch', content={
            'role': 'ROLE_USER', 'extensions': [HITL], 'parts': resolutions()[:1]})
        host.call('direct_protocol', **batch, id='plain', error='invalid_waiting_mode', content={
            'role': 'ROLE_USER', 'parts': [{'text': 'plain'}]})
        assert host.call('direct_protocol', **batch, id='resolve', content={
            'role': 'ROLE_USER', 'extensions': [HITL], 'parts': resolutions()}) == batch
        resolved = wait(batch['tid'], 'TASK_STATE_COMPLETED', configured)
        assert resolved['status']['message']['messageId'] == 'resolved' and not resolved.get('artifacts')
        assert sum(text == 'resolution' for text, _, _ in agent.calls) == 1
        checks.append('direct_structured_wait_and_atomic_reply')
        recovery = host.call('direct_protocol', id='start-recovery', content={
            'role': 'ROLE_USER', 'parts': [{'text': 'recover'}], 'requestHitl': True})
        for attempt in ('rejected', 'uncertain'):
            current = wait(recovery['tid'], 'TASK_STATE_INPUT_REQUIRED', configured)
            assert 'message' not in current['status']
            assert host.call('direct_protocol', **recovery, id=attempt, content={
                'role': 'ROLE_USER', 'extensions': [HITL], 'parts': resolutions()}) == recovery
        current = wait(recovery['tid'], 'TASK_STATE_INPUT_REQUIRED', configured)
        assert current['status']['message']['messageId'] == 'next-question'
        peer = agent.tasks['remote-recover']
        assert peer['attempts'] == 2 and peer['uncertain_reads'] >= 2
        with ThreadPoolExecutor(max_workers=1) as pool:
            canceled = pool.submit(rpc, 'CancelTask', {'id': recovery['tid']}, configured)
            host.until(canceled.done, 'could not cancel the recovered plain wait')
            assert canceled.result()['result']['status']['state'] == 'TASK_STATE_CANCELED'
        checks.append('direct_uncertain_resolution_recovers_plain_wait')
        # Drain the Connector that owns every partition: it hands them all to
        # its peer, and the peer runs the next call.
        drained = host.call('drain_connector')
        assert drained['outcome'] == 'Drained', drained
        assert drained['peer_owns_all'], drained
        after_tid = send('after', sid)['result']['task']['id']
        assert wait(after_tid, 'TASK_STATE_COMPLETED')['artifacts'][0]['parts'] == [{'text': 'after!'}]
        assert agent.headers_by_text['after'] == (None, DEDUP)
        resumed = send('configured-after', configured_task['contextId'], target_url=configured)['result']['task']
        assert wait(resumed['id'], 'TASK_STATE_COMPLETED', configured)
        assert agent.headers_by_text['configured-after'] == agent.headers_by_text['configured']
        contexts = {text: context for text, context, _ in agent.calls}
        assert contexts['after'] == assigned and contexts['configured'] is None, contexts
        assert contexts['configured-after'] == agent.tasks['remote-configured']['context'] != assigned
        checks.append('direct_yaml_registry_and_handoff_headers')
        checks.append('direct_connector_drain_hands_partitions_to_peer')

        external = 'customer/会话-42'

        def external_turn(target, text):
            receipt = host.call('direct_external_submit', agent=target, context=external, text=text)
            task = wait(receipt['tid'], 'TASK_STATE_COMPLETED', base + '/' + target)
            assert task['contextId'] == external != receipt['sid'], task
            assert receipt['tid'].startswith(receipt['sid'] + '.'), receipt
            assert agent.calls[-1] == (text, external, 'remote-' + text), agent.calls
            return receipt

        initial = external_turn('analyst', 'caller-first')
        follow_up = external_turn('analyst', 'caller-again')
        other = external_turn('analyst-yaml', 'caller-other')
        assert initial['tid'] != follow_up['tid']
        assert initial['sid'] == follow_up['sid'] != other['sid']
        checks.append('direct_external_context_reuse_and_target_isolation')

        # A stateless reply leaves the next turn unbound. A subsequent direct
        # message can supply a context, which must survive a conflicting reply.
        unary = base + '/analyst-unary'
        unary_task = send('unary-task', target_url=unary)['result']['task']['id']
        assert wait(unary_task, 'TASK_STATE_COMPLETED', unary)
        unary_message = send('unary-message', target_url=unary)['result']['task']['id']
        assert wait(unary_message, 'TASK_STATE_COMPLETED', unary)
        assert {'unary-task', 'unary-message'} <= {row[0] for row in agent.calls}, agent.calls
        message = send('unary-message-bound', target_url=unary)['result']['task']
        assert wait(message['id'], 'TASK_STATE_COMPLETED', unary)
        for text in ('unary-bind', 'unary-conflict', 'unary-resume'):
            task = send(text, message['contextId'], target_url=unary)['result']['task']
            state = 'TASK_STATE_FAILED' if text == 'unary-conflict' else 'TASK_STATE_COMPLETED'
            assert wait(task['id'], state, unary)['contextId'] == message['contextId']
        assert [(text, context) for text, context, _ in agent.calls if text.startswith('unary-')] == [
            ('unary-task', None), ('unary-message', None), ('unary-message-bound', None),
            ('unary-bind', 'agent/unary-unary-message-bound'),
            ('unary-conflict', 'agent/unary-unary-message-bound'),
            ('unary-resume', 'agent/unary-unary-message-bound'),
        ], agent.calls
        checks.append('direct_message_binding_and_conflict_recovery')
        # A task the agent accepted and then lost ends failed, whichever call
        # says so, instead of being followed forever: the dispatch records
        # why, the Worker ends the task and nothing stays pending.
        pending = host.call('connector_pending')
        lost = [(text, send(text, target_url=base + '/' + target)['result']['task']['id'])
                for text, target in [('lost-query', 'analyst'), ('lost-stream', 'analyst'),
                                     ('lost-poll', 'analyst-unary')]]
        for text, lost_tid in lost:
            host.until(lambda: (host.call('dispatch', action='get', did=lost_tid + '.agent.1') or {})
                       .get('terminal_evidence') == 'remote_task_not_found',
                       f'{text}: the lost remote task did not end the dispatch: {agent.lost_methods}')
            ended = host.call('dispatch', action='get', did=lost_tid + '.agent.1')['view']['execution']
            assert ended['phase'] == 'ended' and ended['outcome'] == 'failed', ended

            def failed(tid=lost_tid, target=base + ('/analyst-unary' if text == 'lost-poll' else '/analyst')):
                return rpc('GetTask', {'id': tid}, target)['result']['status']['state'] == 'TASK_STATE_FAILED'
            host.until(failed, f'{text}: the Worker did not end the task')
        # One definite answer each, and no call after it.
        host.call('tick', count=20)
        assert agent.lost_methods == {'remote-lost-query': ['GetTask'],
                                      'remote-lost-stream': ['GetTask', 'SubscribeToTask'],
                                      'unary-lost-poll': ['GetTask']}, agent.lost_methods
        assert host.call('connector_pending') == pending
        checks.append('direct_lost_remote_task_fails_the_dispatch')

        pending = host.call('connector_pending')
        for text, target in [('empty-stream', 'analyst'), ('first-error', 'analyst'),
                             ('never-attempted', 'analyst-blocked'), ('mesh-down', 'analyst-grpc')]:
            send(text, target_url=base + '/' + target)
        # Unknown first results are resent only while the agent declares
        # idempotent starts; unsent ones are retried a bounded number of times.
        # Each ends unresolved and held, never failed or completed.
        host.until(lambda: host.call('connector_pending') == pending + 4,
                   'unknown and unsent first results did not settle as pending')
        texts = [row[0] for row in agent.calls]
        assert texts.count('empty-stream') >= 1 and texts.count('first-error') >= 1, agent.calls
        assert 'never-attempted' not in texts and 'mesh-down' not in texts, agent.calls
        checks.append('direct_first_results_across_bindings')

        def dispatch(tid):
            return host.call('dispatch', action='get', did=tid + '.agent.1')

        started = send('lost-start-reply')['result']['task']
        ambiguous = started['id']
        host.call('trace_worker_session', sid=started['contextId'], start=True)
        host.until(agent.start_received.is_set, 'agent never received the first start')
        wait(ambiguous, 'TASK_STATE_WORKING')
        host.assert_start_reuses_checkpoint(started['contextId'])
        assert dispatch(ambiguous)['view']['execution']['phase'] == 'sending'
        held = host.call('connector_pending')
        # Only the Store clock moves. A retry cannot rely on the actor's earlier
        # time check: begin_send must decide against the durable deadline.
        host.call('advance_connector_store_clock', millis=120_000)
        agent.release_reply.set()
        host.until(lambda: host.call('connector_pending') == held + 1, 'ambiguous start did not settle as pending')
        seen = dispatch(ambiguous)
        assert seen['view']['execution']['phase'] == 'sending' and seen['terminal_evidence'] is None, seen
        assert [row[0] for row in agent.calls].count('lost-start-reply') == 1, agent.calls
        checks.append('direct_expired_sending_does_not_resend')

        unsent = send('expired-before-send')['result']['task']['id']
        host.until(lambda: (dispatch(unsent) or {}).get('terminal_evidence') == 'start_deadline_expired',
                   'unsent dispatch did not record the deadline failure')
        ended = dispatch(unsent)['view']['execution']
        assert ended['phase'] == 'ended' and ended['outcome'] == 'failed', ended
        assert all(row[0] != 'expired-before-send' for row in agent.calls), agent.calls
        checks.append('direct_expired_claimed_never_sent')

        # Branch 1: abnormal membership loss (`Renewal::Lost`, not drain) while
        # a batch of hints hits transient claim failures before partition handoff.
        loss_stage = host.call('direct_connector_membership_loss_stage', agent_url=agent_url)
        assert loss_stage['run_error'] == 'membership_lost', loss_stage
        assert loss_stage['partition_owner_before_takeover'] == 'conn-loss-a', loss_stage
        assert agent.loss_held_started.is_set()
        assert loss_stage['held_phase_after_loss'] == 'accepted', loss_stage
        assert loss_stage['post_loss_claims'] == 0, loss_stage
        assert loss_stage['retry_a_phase_before_takeover'] == 'created', loss_stage
        assert loss_stage['retry_b_phase_before_takeover'] == 'created', loss_stage
        pre_takeover_starts = [t for t, _, _ in agent.calls if t in ('loss-retry-a', 'loss-retry-b')]
        assert pre_takeover_starts == [], f'old instance started pending retry tasks: {pre_takeover_starts}'
        agent.loss_held_release.set()
        loss_done = host.call('direct_connector_membership_loss_finish')
        assert loss_done['held_execution']['phase'] == 'ended' and loss_done['held_execution']['outcome'] == 'completed', loss_done
        assert loss_done['peer_owner'] == 'conn-loss-b', loss_done
        assert loss_done['retry_a_execution']['phase'] == 'ended' and loss_done['retry_a_execution']['outcome'] == 'completed', loss_done
        assert loss_done['retry_b_execution']['phase'] == 'ended' and loss_done['retry_b_execution']['outcome'] == 'completed', loss_done
        post_takeover_starts = [t for t, _, _ in agent.calls if t in ('loss-retry-a', 'loss-retry-b')]
        assert sorted(post_takeover_starts) == ['loss-retry-a', 'loss-retry-b'], post_takeover_starts
        checks.append('direct_connector_membership_loss_stops_retry_claims')

        # Branch 2: large-batch command handoff across the 4096 and 4097
        # boundaries (both initial tail replay and live XREAD), verifying cursor
        # advancement and zero prefix re-read by actual stream IDs read by peer.
        batch_handoff = host.call('direct_connector_large_batch_handoff_e2e', agent_url=agent_url)
        for case_name in ('tail_4096', 'tail_4097', 'live_4097'):
            case = batch_handoff[case_name]
            assert case['handoff_outcome'] == 'Drained', (case_name, case)
            assert case['peer_owns_all'] is True, (case_name, case)
            assert case['handoff_resume_cursor'] == case['last_handled_id'], (case_name, case)
            assert case['peer_range_calls'] == 0, (case_name, case)
            assert case['reread_prefix_count'] == 0, (case_name, case)
            assert case['after_ids_read'] == [case['after_stream_id']], (case_name, case)
            assert case['after_execution']['phase'] == 'ended' and case['after_execution']['outcome'] == 'completed', (case_name, case)
        for expected_text in ('batch-tail4096-after', 'batch-tail4097-after', 'batch-live4097-after'):
            assert any(text == expected_text for text, _, _ in agent.calls), (expected_text, agent.calls[-10:])
        checks.append('direct_connector_large_batch_handoff_no_reread')
    finally:
        agent.release_reply.set()
        agent.loss_held_release.set()
        for task in list(agent.tasks.values()):
            task['cancel'].set()
        agent.shutdown()
        agent.server_close()
        thread.join()
