import { Button } from '@/components/ui/Button';
import { Textarea } from '@/components/ui/Textarea';
import { ArrowLeft, ArrowUpRight, CheckCircle2, Copy, GitCompare, Trophy } from 'lucide-react';
import React, { useState } from 'react';
import { esc, useRead, useWrite, type Row, type Task } from './api';
import { Choice, ChoiceItem } from './Choice';
import { Hint, Json, labels, live, Mark, pending, points, state, Status, title, when } from './common';
import type { Draft } from './Editor';
import { BotResult, CaseTable, PatchView, type EvidenceData } from './Result';

function FeedbackDocuments({ names, path }: { names: string[]; path: string }) {
  const [doc, choose] = useState('');
  const { data, error } = useRead<{ data: unknown }>(doc ? path + '?document=' + esc(doc) : '');
  return (
    <>
      <label>
        反馈文档
        <Choice label="反馈文档" value={doc} onChange={(value) => choose(value)}>
          <ChoiceItem value="">选择文档查看详情</ChoiceItem>
          {names.map((name) => (
            <ChoiceItem key={name} value={name}>
              {name}
            </ChoiceItem>
          ))}
        </Choice>
      </label>
      {doc && (data ? <Json value={data.data} /> : <Hint error={error} loading />)}
    </>
  );
}
function Evidence({ row, refresh }: { row: Row; refresh: number }) {
  const [key, select] = useState('');
  const run = 'runs/' + esc(row.run_id),
    ev = 'evaluations/' + esc(row.run_id);
  const tabs: Record<string, string> = {
    ...(row.candidate_id ? { 候选改动: run + '/candidates/' + esc(row.candidate_id) + '/diff' } : {}),
    策略输入: run + '/strategy-input',
    策略输出: run + '/strategy-output',
    运行事件: run + '/events',
    ...(row.score || ['eval_queued', 'evaluation_running'].includes(row.stage) ? { 逐题评测: ev + '/cases' } : {}),
    ...(row.score ? { 评测反馈: ev + '/feedback' } : {}),
  };
  const activeKey = tabs[key] ? key : Object.keys(tabs)[0];
  const { data, error } = useRead<EvidenceData>(tabs[activeKey], refresh, activeKey === '逐题评测');
  return (
    <div className="rs-inset">
      {row.status === 'failed' && (
        <div role="alert" className="rs-error">
          本轮失败{row.error?.code ? '（' + row.error.code + '）' : ''}
          。请查看运行事件和策略输出，确认原因后再复用配置。
        </div>
      )}
      <div className="rs-tabs">
        {Object.keys(tabs).map((k) => (
          <Button key={k} aria-pressed={activeKey === k} onClick={() => select(k)}>
            {k}
          </Button>
        ))}
      </div>
      {data?.documents?.length ? <FeedbackDocuments names={data.documents} path={ev + '/feedback'} /> : null}
      {data ? (
        activeKey === '逐题评测' && data.items ? (
          <CaseTable items={data.items} />
        ) : data.genome_patch?.ops?.length ? (
          <PatchView patch={data.genome_patch} />
        ) : data.patches ? (
          data.patches.map((d) => (
            <div key={d.repo}>
              <b>{d.repo}</b>
              <Json value={d.diff} />
            </div>
          ))
        ) : (
          <Json value={data.diff || data} />
        )
      ) : (
        <Hint error={error} loading />
      )}
    </div>
  );
}
function Receipt({ task }: { task: Task }) {
  const d = task.delivery;
  const links = d?.repositories || (d?.url ? { PR: { url: d.url } } : {});
  return (
    <>
      {Object.entries(links).map(([key, r]) =>
        /^https:\/\//i.test(r.url) ? (
          <a key={key} href={r.url} target="_blank" rel="noreferrer">
            {key} · 查看 PR <ArrowUpRight />
          </a>
        ) : null,
      )}
      {(d?.error_code || d?.code) && (
        <p role="alert">
          {d.error_code === 'target_changed'
            ? 'Bot 或草稿已发生变化，交付已停止。请先检查草稿，再决定发布或回滚。'
            : d.error_code || d.code}
        </p>
      )}
      {task.auto_draft?.reason && <p>{task.auto_draft.reason}</p>}
    </>
  );
}
interface Props {
  id: string;
  refresh: number;
  back: () => void;
  edit: (d: Draft) => void;
  changed: (id?: string) => void;
}
export function Detail({ id, refresh, back, edit, changed }: Props) {
  const { data: t, error } = useRead<Task>('tasks/' + esc(id), refresh, false, true);
  const [active, select] = useState('');
  const [reason, write] = useState('');
  const action = useWrite();
  const best = t?.best_candidate;
  const automaticPR = t?.create_pr_after_approval || t?.config?.delivery?.create_pr_after_approval;
  const selected = t?.rounds?.find((r) => r.run_id === (active || best?.run_id || t.run_id));
  function decide(decision: string) {
    if (error || !best || !t || !pending(t) || !reason.trim()) return;
    const text =
      decision === 'reject' ? '确认拒绝该候选？' : automaticPR ? '确认批准该候选并自动创建 PR？' : '确认批准该候选？';
    if (window.confirm(text))
      void action.send(
        'runs/' + esc(best.run_id) + '/review',
        { decision, reason, candidate_id: best.candidate_id, evaluation_id: best.evaluation_id },
        () => changed(),
      );
  }
  return (
    <>
      <div className="rs-header">
        <Button onClick={back}>
          <ArrowLeft />
          返回列表
        </Button>
        <h2>进化详情</h2>
      </div>
      {t && error && <Hint error={'刷新失败，正在显示上次结果。' + error} />}
      {!t ? (
        <Hint error={error} loading />
      ) : (
        <>
          <section className="rs-card">
            <div className="rs-head">
              <h3>
                <Mark bot={t.kind === 'bot'} />
                {title(t)}
              </h3>
              <Status value={state(t)} />
            </div>
            <p>
              {t.bot_id && <>{t.bot_id} · </>}
              {when(t.started_at)} · {t.strategy_ref} · 第 {t.round} / {t.max_rounds} 轮
              {t.loop_status === 'stopped:all_passed' && t.round < t.max_rounds && ' · 全部通过，提前结束'}
            </p>
            {t.kind === 'bot' && <BotResult task={t} />}
            {t.kind !== 'bot' && best && (
              <div className="rs-note">
                <Trophy /> {t.selection_final ? '最优候选' : '当前最佳'} · 第 {best.round} 轮　通过 {points(best)} 题{' '}
                {typeof best.judge_mean === 'number' && ' · 均分 ' + best.judge_mean.toFixed(2)}
              </div>
            )}
            {t.kind !== 'bot' && t.delivery_decision && <p>{t.delivery_decision.explanation}</p>}
            <Receipt task={t} />
            {t.review && t.auto_draft?.status !== 'submitted' && <p>审核意见 · {t.review.reason}</p>}
            <div className="rs-task-tools">
              {t.config && (
                <details>
                  <summary>查看任务配置</summary>
                  <Json value={t.config} />
                </details>
              )}
              {t.review && t.auto_draft?.status === 'submitted' && (
                <details>
                  <summary>自动审核记录</summary>
                  <p>{t.review.reason}</p>
                </details>
              )}
              <div className="rs-actions">
                {t.config && (
                  <Button onClick={() => edit({ config: t.config })}>
                    <Copy />
                    复用配置
                  </Button>
                )}
                {live(t.status) && (
                  <Button
                    disabled={!!error || action.saving}
                    onClick={() => {
                      if (window.confirm('确认停止当前进化任务？'))
                        void action.send('runs/' + esc(t.run_id) + ':cancel', {}, () => changed());
                    }}
                  >
                    取消任务
                  </Button>
                )}
                {['failed', 'cancelled', 'expired'].includes(t.status) && (
                  <Button
                    disabled={!!error || action.saving}
                    onClick={() =>
                      action.send<{ run_id: string }>('runs/' + esc(t.run_id) + ':retry', {}, (r) => changed(r.run_id))
                    }
                  >
                    重试本轮
                  </Button>
                )}
                {best &&
                  t.kind === 'bot' &&
                  t.draft_only &&
                  !t.auto_draft &&
                  t.review_status === 'approve' &&
                  t.delivery_status === 'not_started' && (
                    <Button
                      disabled={!!error || action.saving}
                      onClick={() => {
                        if (window.confirm('确认将获选候选写入 Bot 草稿？正式版不会改变。'))
                          void action.send('runs/' + esc(best.run_id) + ':apply', {}, () => changed());
                      }}
                    >
                      交付到草稿
                    </Button>
                  )}
                {best &&
                  t.kind === 'repo' &&
                  t.review_status === 'approve' &&
                  t.delivery_status === 'not_started' &&
                  !automaticPR && (
                    <Button
                      disabled={!!error || action.saving}
                      onClick={() => action.send('runs/' + esc(best.run_id) + ':create-pr', {}, () => changed())}
                    >
                      申请创建 PR
                    </Button>
                  )}
              </div>
            </div>
          </section>
          <section className="rs-card">
            <h3>进化轮次</h3>
            {t.rounds?.map((r) => (
              <React.Fragment key={r.run_id}>
                <Button className="rs-line" onClick={() => select(r.run_id)} aria-expanded={selected === r}>
                  <b>第 {r.round} 轮</b>
                  <span>
                    {r.run_id === best?.run_id
                      ? t.selection_final
                        ? '★ 最优候选'
                        : '当前最佳'
                      : r.score?.gate === 'FAIL'
                      ? '评测未通过'
                      : live(r.status)
                      ? labels[r.stage] || r.stage
                      : labels[r.outcome || ''] || labels[r.stage] || r.stage}
                  </span>
                  {typeof r.score?.judge_mean === 'number' && <small>均分 {r.score.judge_mean.toFixed(2)}</small>}
                  <strong>{points(r.score)}</strong>
                  <Status value={r.status} />
                </Button>
                {selected === r && <Evidence row={r} refresh={refresh} />}
              </React.Fragment>
            ))}
          </section>
          {pending(t) && best && (
            <section className="rs-card rs-form">
              <h3>审核第 {best.round} 轮候选</h3>
              <p>{automaticPR ? '批准后自动创建 PR，合并仍由人工确认。' : '请核对候选改动与评测结果。'}</p>
              <Textarea
                aria-label="审核意见"
                placeholder="请填写审核理由"
                maxLength={1000}
                value={reason}
                onChange={(e) => write(e.target.value)}
              />
              <fieldset className="rs-actions" disabled={!!error || action.saving || !reason.trim()}>
                <Button onClick={() => decide('reject')}>拒绝</Button>
                <Button className="rs-primary" onClick={() => decide('approve')}>
                  <CheckCircle2 />
                  批准候选
                </Button>
              </fieldset>
            </section>
          )}
          {action.error && <Hint error={action.error} />}
        </>
      )}
    </>
  );
}

const differences: Record<string, string> = {
  target: '起点版本',
  scope: '修改范围',
  dataset: '数据版本',
  evaluation: '评测条件',
  inputs: '输入证据',
  budget: '轮次或门槛',
  incomplete: '存在未完成任务或无有效成绩',
  unverified: '缺少版本证据',
  live_inputs: '动态会话或反馈',
};
export function Compare({ ids, clear, refresh }: { ids: string[]; clear: () => void; refresh: number }) {
  const { data, error } = useRead<{ comparable: boolean; differences: string[]; items: Task[] }>(
    'experiments/compare?ids=' + ids.map(esc).join(','),
    refresh,
  );
  return (
    <section className="rs-card">
      <div className="rs-head">
        <h3>
          <GitCompare />
          实验对比
        </h3>
        <Button onClick={clear}>重新选择</Button>
      </div>
      {!data ? (
        <Hint loading error={error} />
      ) : (
        <>
          <p className="rs-note">
            {data.comparable
              ? '已核对实验条件。以第一项为参照，差值按最优候选通过题数计算。'
              : '仅并列展示，不计算提升。需核对 ' + data.differences.map((d) => differences[d] || d).join('、')}
          </p>
          <div className="rs-scroll">
            <table>
              <thead>
                <tr>
                  <th>实验 / 策略版本</th>
                  <th>逐轮通过题数</th>
                  <th>最优成绩</th>
                  <th>差值</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((t) => (
                  <tr key={t.task_id}>
                    <td>
                      <b>{title(t)}</b>
                      <small>{t.strategy_ref}</small>
                    </td>
                    <td>
                      <div className="rs-bars">
                        {t.trend?.map((s, i) => (
                          <div key={i}>
                            <span className="sr-only">第 {i + 1} 轮</span>
                            <i style={{ width: (s ? (100 * s.passed) / s.total : 0) + '%' }} />
                            {s?.passed ?? '—'}
                          </div>
                        ))}
                      </div>
                    </td>
                    <td>{points(t.best_candidate)}</td>
                    <td>
                      {typeof t.passed_delta !== 'number' ? '—' : (t.passed_delta > 0 ? '+' : '') + t.passed_delta}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
