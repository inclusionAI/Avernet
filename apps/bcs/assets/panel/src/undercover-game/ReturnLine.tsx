import React, { useState } from 'react';
import { Workflow, liveSpeech } from './Workflow';
import type { StateMachineRunGraph, UndercoverGameViewModel } from './types';

import { stepOf, stepName, type LineMark } from './returnPoint';

interface LineProps {
  step: number;
  model: UndercoverGameViewModel;
  graph?: StateMachineRunGraph;
  finished: boolean;
  active: boolean;
  expired: boolean;
  offline: boolean;
  checking: boolean;
  announcement?: string | null;
  onTop?: () => void;
  mark?: LineMark;
  onMark: (mark?: LineMark) => void;
}

const seat = (n: number) => n + '号';

// The marker only remembers which public facts were visible. Rebuild the text from
// this projection on every render, including when a speech run turns into a vote.
export function ReturnLine({ step, model, graph, finished, active, expired, offline, checking, mark, onMark, onTop, announcement }: LineProps) {
  const { params: p, actors } = model;
  const voting = p.phase.includes('vot');
  const pk = p.phase.startsWith('pk_');
  const [all, setAll] = useState(false);
  // Reread the same public delta beside the active form. Only the
  // numeric read position survives here, scoped to this mounted attempt.
  const [review, setReview] = useState<{ run: string; point: LineMark; open: boolean }>();
  const run = step + '.' + p.attempt;
  const current = !mark && review?.run === p.runId + '/' + run ? review : undefined;
  const point = mark ?? current?.point;
  const filtered = mark ? !all : Boolean(current?.open);
  const entries: { id: string; label: string; lines: string[]; order: number }[] = [];
  const keys = new Set<string>();
  const seenSpeakers: string[] = [];
  const prior = new Set(point?.keys);
  let skipped = 0;
  let clues = 0;
  function add(id: string, label: string, facts: [string, string][], order = Infinity) {
    const lines = [];
    for (const [key, text] of facts) {
      const identity = id + '/' + key;
      keys.add(identity);
      if (!filtered || !prior.has(identity)) lines.push(text);
      if (order !== Infinity && order % 2 === 0) {
        if (!prior.has(identity)) clues++;
        else if (order === point?.step) skipped++;
      }
    }
    if (lines.length) entries.push({ id, label, lines, order });
  }

  for (const item of p.publicHistory) {
    const tie = item.stage === 'pk';
    if (item.round > p.round || (item.round === p.round && (tie && !pk || tie === pk && !voting))) continue;
    const position = stepOf(item.round, tie, false);
    add(String(position), stepName(position), item.speeches.map(x => [
      String(x.seatNumber), seat(x.seatNumber) + ' ' + x.displayName + '　' + x.text,
    ]), position);
  }
  for (const item of p.voteHistory ?? []) {
    const tie = item.stage === 'pk';
    if (item.round > p.round || (item.round === p.round && (!pk || tie))) continue;
    const position = stepOf(item.round, tie, true);
    add(String(position), stepName(position) + ' · 已计票', [['0',
      item.counts.map(x => seat(x.seatNumber) + ' ' + x.votes + '票').join('　') || '无有效票',
    ]], position);
  }
  const seats = (ids: string[]) => p.players.filter(x => ids.includes(x.actorId)).map(x => seat(x.seatNumber)).join('、');
  const out = actors.filter(a => a.state === 'eliminated').map(a => a.actor.actorId);
  const players = actors.filter(a => a.kind === 'player');
  const live = players.filter(a => a.state !== 'eliminated');
  const moving = live.filter(a => ['running', 'ready'].includes(a.node?.status ?? '')).map(a => a.actor.actorId);
  const meOut = out.includes(p.currentViewerActorId ?? '');
  const verb = voting ? '投票' : '发言';
  const closed = finished || model.terminal;
  const halted = !finished && (model.status === 'failed' || model.status === 'aborted');
  const opening = graph?.nodes.some(n => n.node_id === 'vote_start' && n.status === 'running');
  const published = p.publicHistory.some(x => x.round === p.round && (x.stage === 'pk') === pk);
  const action = finished ? '本局结束' : checking ? '正在核对当前操作' : offline ? '同步中断'
    : halted ? '本阶段中断' : expired ? '操作已过期' : active ? '轮到你' + verb
    : model.terminal ? '本阶段已结束' : !graph ? '正在同步'
    : opening ? '准备开票'
    : moving.length ? (voting ? '收票中 · 还差 ' + (model.totalTurns - model.completedTurns) + ' 席' : seats(moving) + ' 发言中')
    : actors.some(a => a.kind === 'host' && a.node?.status === 'running') ? (voting ? '主持人计票中' : '主持人汇总中') : '等待节点更新';
  const change = voting ? '重新投票，旧票作废' : '重新发言，旧发言作废';
  const now = stepName(step);
  const spoken = !voting && !finished && p.phase.includes('speak');
  const progress: [string, string][] = [];
  for (const id of p.turnOrder) {
    const actor = live.find(a => a.actor.actorId === id);
    if (actor?.node?.status !== 'completed' || !('seatNumber' in actor.actor)) continue;
    const clue = spoken && graph && liveSpeech(actor, p.runId);
    // When the referee publishes this turn, a speech already read before
    // leaving must not become a second new clue. Keep no copy of its words.
    const number = actor.actor.seatNumber;
    if (clue) seenSpeakers.push(step + '/' + number);
    // The graph can report completion before the public text is readable.
    // A placeholder never counts as having seen the actual clue.
    const key = number + '.' + (actor.node.attempt ?? 0);
    const pending = spoken && !clue && !prior.has(run + '/' + key);
    progress.push([pending ? key + '.0' : key, seat(number) + ' ' + (clue || '已' + verb)]);
  }
  if (finished) add('1', '终局', [['0', '主持人已公布结果']]);
  const summary = halted ? '本阶段中断' : closed ? (voting ? '已结束收票' : '发言结束')
    : p.attempt > 1 ? change : opening ? '准备开票' : voting ? '并行收票' : '依次发言';
  // A run can stop without another ballot arriving. Its transition is
  // independently observable, even if the seat receipts haven't changed.
  const stateKey = halted ? '0.1' : closed ? '0.2' : opening && p.attempt === 1 ? '0.3' : '0';
  add(run, now, [[stateKey, summary], ...progress]);
  add('0', '已出局', p.players.filter(x => out.includes(x.actorId)).map(x => [String(x.seatNumber), seat(x.seatNumber)]));
  entries.sort((a, b) => a.order === b.order ? 0 : b.order - a.order);
  const count = [...keys].filter(key => !prior.has(key)).length;
  return <div className="line" data-region="return-line" data-step={step} tabIndex={-1}>
    <div className="signal">
      <div><strong>{action}</strong>
        {meOut && <b>你已出局 · 旁观</b>}
        {pk && !closed && <span>{voting ? '平票加赛 · 存活玩家可投' : '平票加赛 · 发言席'}　{seats(p.pkCandidates ?? [])}</span>}
        {p.attempt > 1 && !closed && <span>{change}</span>}
        {mark && voting && !closed && !offline &&
          <span>{published && clues + ' 条新发言 · '}已收 {model.completedTurns} 票</span>}
      </div>
      {/* Keep the retry target in the tab order during a pending read. */}
      {(!finished || mark) && <button type="button" aria-disabled={checking || undefined} disabled={!mark && (offline || !graph)} onClick={() => {
        if (checking) return;
        setReview(mark ? { run: p.runId + '/' + run, point: mark, open: false } : undefined);
        onMark(mark ? undefined : { keys: [...keys, ...seenSpeakers], step, attempt: p.attempt });
        setAll(false);
      }}>{mark ? '回到当前' : '标记离席'}</button>}
    </div>
    <ol className="stops" aria-label="座位状态">
      {players.map(({ actor, state, node }) => {
        if (!('seatNumber' in actor)) return null;
        const self = actor.actorId === p.currentViewerActorId;
        const status = state === 'eliminated' ? '出局' : node?.status === 'completed' ? '完成' : finished ? '结束'
          : node?.status === 'retry_scheduled' ? '重试' : node?.status === 'failed' ? '失败'
          : halted && p.turnOrder.includes(actor.actorId) ? '已中断'
          : self && expired ? '已过期' : moving.includes(actor.actorId) ? (offline ? '待同步' : '当前') : '';
        return <li key={actor.actorId} data-stop={status}>
          <b>{actor.seatNumber}</b>
          <span>{self ? '你' : actor.displayName}</span>
          <small>{status === '当前' ? voting ? '待投' : '发言中'
            : status || (p.turnOrder.includes(actor.actorId) ? '等待' : '旁观')}</small>
        </li>;
      })}
    </ol>
    <div className="tracks">
      <section aria-label="对局时间线">
        <h3>{mark || filtered ? '新增 ' + count + ' 项' : '对局时间线'}
          {mark && <button type="button" onClick={() => setAll(!all)}>{all ? '只看新增' : '看全部'}</button>}
          {current && <button type="button" onClick={() => setReview({ ...current, open: !filtered })}>
            {filtered ? '看全部' : '回看新增'}
          </button>}
        </h3>
        {mark && <p>离席标记　{stepName(mark.step)}</p>}
        {current?.open && <p role="status">从{stepName(current.point.step)}起{active && !offline && !expired && !checking && ' · 可继续操作'}</p>}
        {filtered && skipped > 0 && <p>已收起 {skipped} 席发言，若曾重开请看全部。</p>}
        {!entries.length && <p>尚无新增公开记录</p>}
        {voting && !published &&
          <p>本阶段暂无公开发言记录</p>}
        {entries.map(item => <details key={item.id} open={filtered || item.order === Infinity || (voting && item.order === step - 1)}>
          <summary>{item.label}</summary>
          {item.id === run && voting
            ? <div>{item.lines.join('　')}</div>
            : item.lines.map((text, i) => <div key={i}>{text}</div>)}
        </details>)}
        {announcement && !opening && <details><summary>主持人公告</summary><div>{announcement}</div></details>}
      </section>
      <Workflow model={model} graph={graph} timeline>
        {onTop && <button type="button" onClick={onTop}>回到进度 ↑</button>}
      </Workflow>
    </div>
  </div>;
}