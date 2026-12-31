"""Shared Bench lifecycle; runtime and output are injected by the CLI."""
import time
from .contracts import Runtime, Output
from .grading import code_grade
from .evaluation import evaluation_request
from .transcript import build_transcript
from .peer import freeze, peer_delivery, peer_timing


def run(case: dict, runtime: Runtime, output: Output, judge_timeout=120, poll_interval=2):
    def progress(message):
        # Logging failure must not prevent owned-resource cleanup.
        try:
            output.progress(message)
        except OSError:
            pass

    info = {'run_id': output.run_id, 'case_id': case['meta']['id'], 'strategy': runtime.metadata.get('strategy', 'manager_worker'),
            'case_sha256': case.get('case_sha256'), 'started_at': time.time()}
    result = {'execution_status': 'environment_error', 'grading_status': 'skipped',
              'score': None, 'max_score': 1, 'breakdown': {}, 'evidence_complete': False,
              'evidence_stable': False, 'total_tokens': None, 'usage_complete': False}
    evidence = {'messages': [], 'session': {}}
    transcript = []
    started = None
    try:
        progress('准备本次运行')
        runtime.prepare()
        info.update(runtime.metadata, phase='submitting')
        output.write_json('run.json', info)
        started = time.monotonic()
        timeout = case['meta']['timeout_seconds']
        submitted_at = time.time()
        deadline_ms = int((submitted_at + timeout) * 1000)
        if info['strategy'] == 'peer_to_peer':
            info['peer_started_ms'] = int(submitted_at * 1000)
            runtime.metadata['peer_deadline_ms'] = deadline_ms
        info.update(runtime.submit(case['sections']['Prompt'].strip(), case['entry_member']))
        info['phase'] = 'executing'
        output.write_json('run.json', info)
        progress(f"策略: {info['strategy']}; Group: {info.get('group_id')}; Session: {info.get('session_id')}")
        peer = info['strategy'] == 'peer_to_peer'
        deadline = started + timeout
        last_notice = None
        result['execution_status'] = 'timeout'
        final_check = timeout <= 0
        while not final_check:
            remaining = deadline - time.monotonic()
            final_check = remaining <= 0
            try:
                state = runtime.poll(2 if final_check else max(.1, min(30, remaining)))
            except TimeoutError:
                if not final_check and time.monotonic() >= deadline:
                    continue
                raise RuntimeError('Cannot confirm task status') from None
            evidence['session'] = state.get('session', {})
            output.write_json('evidence/session.json', evidence['session'])
            status = state['status']
            now = time.monotonic()
            if last_notice is None or now - last_notice >= 30 or status != 'running':
                progress(f"执行状态: {status}; 已执行 {int(now - started)}s / {case['meta']['timeout_seconds']}s")
                last_notice = now
            if peer and status in ('idle', 'running') and (status == 'idle' or now >= deadline):
                reason = 'window' if now >= deadline else 'idle'
                cutoff = deadline_ms if reason == 'window' else min(int(time.time() * 1000), deadline_ms)
                runtime.metadata.update(peer_cutoff_ms=cutoff, peer_close_reason=reason)
                result.update(execution_status='completed', peer_close_reason=reason, peer_cutoff_ms=cutoff)
                progress(f'P2P 收卷: {reason}；截止时间: {cutoff}')
                break
            if status == 'completed' and now >= deadline:
                completed_at = evidence['session'].get('completed_at')
                if type(completed_at) is not int or completed_at <= 0:
                    raise ValueError('Missing completion time at deadline')
                if completed_at > deadline_ms:
                    break
            if status != 'running':
                if status not in ('completed', 'failed', 'cancelled', 'timeout'):
                    raise ValueError('Unsupported normalized execution status')
                final = state.get('output')
                if status == 'completed' and (not isinstance(final, str) or not final.strip()):
                    status = 'failed'
                result['execution_status'] = status
                if status == 'completed':
                    output.write_text('artifacts/final.md', final)
                break
            if final_check:
                break
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
    except KeyboardInterrupt:
        result['execution_status'] = 'cancelled'
    except Exception as error:
        result['execution_status'] = 'environment_error'
        result['error_type'] = type(error).__name__
        progress(f"执行异常: {type(error).__name__}；检查本次私有运行日志")
    finally:
        if started is not None:
            result['execution_seconds'] = time.monotonic() - started
        progress(f"执行结果: {result['execution_status']}")
        try:
            boundary = runtime.quiesce(result['execution_status'])
            result['evidence_stable'] = boundary.get('evidence_stable') is True
            if boundary.get('peer_cutoff_error'):
                progress(f"P2P 工件无法按截止时间确认，跳过评分：{boundary['peer_cutoff_error']}")
            result['cleanup'] = boundary
        except Exception as error:
            result['cleanup'] = {'quiesce_error': type(error).__name__}
            progress('警告：证据边界未确认，跳过质量评分')
        try:
            collected = runtime.collect()
            evidence.update({k: collected[k] for k in ('messages', 'session') if k in collected})
            # Evidence must not overwrite execution/grade facts.
            for key in ('evidence_complete', 'usage_complete', 'total_tokens', 'tool_calls',
                        'group_messages_complete', 'member_evidence', 'evidence_origin'):
                if key in collected.get('summary', {}):
                    result[key] = collected['summary'][key]
            if 'peer_cutoff_ms' in result:
                rows = freeze(evidence['messages'], info['session_id'], result['peer_cutoff_ms'])
                evidence['messages'] = rows
                delivery = peer_delivery(rows, runtime.metadata)
                result['peer_delivery'] = delivery
                result.update(peer_timing(delivery, info['peer_started_ms'], result['peer_cutoff_ms']))
                output.write_text('artifacts/final.md', delivery['text'] if delivery else '')
            output.write_json('evidence/session.json', evidence['session'])
            output.write_json('evidence/group-messages.json', evidence['messages'])
            transcript = collected.get('transcript')
            if transcript is None:
                transcript = build_transcript(evidence['messages'], info.get('session_id', ''))
            if not isinstance(transcript, list):
                raise ValueError('Judge transcript must be a message list')
            if 'peer_cutoff_ms' in result:
                transcript = freeze(transcript, info['session_id'], result['peer_cutoff_ms'])
            output.write_json('artifacts/transcript.json', transcript)
        except Exception as error:
            result['evidence_complete'] = False
            result['collection_error'] = type(error).__name__
        finally:
            try:
                result.setdefault('cleanup', {}).update(runtime.release())
            except Exception as error:
                result.setdefault('cleanup', {}).update(resources_released=False, release_error=type(error).__name__)
                progress('警告：自有资源清理未确认，请检查运行结果')
        info.update(runtime.metadata)
        if result['execution_status'] == 'completed' and result['evidence_stable'] and result['evidence_complete']:
            try:
                output.write_json('artifacts/bcn-evidence.json', {'run': info, 'result': result, **evidence})
                kind = case['meta']['grading_type']
                if kind in ('automated', 'hybrid'):
                    progress('执行代码评分')
                    auto = code_grade(case, output.artifacts, judge_timeout, transcript)
                    result['breakdown']['automated'] = auto
                if kind == 'automated':
                    result.update(score=sum(auto.values()) / len(auto), grading_status='completed')
                else:
                    result['grading_status'] = 'awaiting_evaluation_agent'
            except Exception as error:
                result.update(grading_status='error', grading_error_type=type(error).__name__)
        if result['grading_status'] == 'skipped':
            progress('未满足正式收卷/证据条件，未评分；仍交接分析报告')
        result['report_status'] = 'awaiting_evaluation_agent'
        info.update(finished_at=time.time(), phase='finished')
        if 'peer_cutoff_ms' in result:
            result['bench_seconds'] = round(info['finished_at'] - info['started_at'], 3)
            if not (result['evidence_stable'] and result['evidence_complete']):
                result['delivery_seconds'] = None
        output.save_result(info, result)
        output.write_json('evaluation-request.json', evaluation_request(case))
        progress(f"执行={result['execution_status']}；评分={result['grading_status']}；得分={result['score'] if result['score'] is not None else '未评分'}")
        progress('evaluation-request.json 已就绪；等待独立评测 Agent 生成报告')
    return result
