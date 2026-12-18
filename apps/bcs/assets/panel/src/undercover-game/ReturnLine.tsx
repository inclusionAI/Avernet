import React, { useState } from 'react';
import { Workflow, liveSpeech } from './NotebookScene';
import type { StateMachineRunGraph, UndercoverGameViewModel } from './types';

export interface LineMark { keys: Set<string>; from: string }

interface LineProps {
  model: UndercoverGameViewModel;
  graph?: StateMachineRunGraph;
  finished: boolean;
  active: boolean;
  offline: boolean;
  mark?: LineMark;
  onMark: (mark?: LineMark) => void;
}

const seat = (n: number) => n + '号';

// The marker only remembers which public facts were visible. Rebuild the text from
// this projection on every render, including when a speech run turns into a vote.
export function ReturnLine({ model, graph, finished, active, offline, mark, onMark }: LineProps) {
  const { params: p, actors } = model;
  const voting = p.phase.includes('vot');
  const pk = p.phase.startsWith('pk_');
  const [all, setAll] = useState(false);
  const entries: { id: string; label: string; lines: string[]; order: number }[] = [];
  const keys = new Set<string>();
  const seenSpeakers: string[] = [];
  function add(id: string, label: string, facts: [string, string][], order = Infinity) {
    const lines = [];
    for (const [key, text] of facts) {
      const identity = id + '/' + key;
      keys.add(identity);
      if (all || !mark?.keys.has(identity)) lines.push(text);
    }
    if (lines.length) entries.push({ id, label, lines, order });
  }

  const stage = (round: number, tie: boolean) => '第 ' + round + ' 轮' + (tie ? ' · PK' : '');
  for (const item of p.publicHistory) {
    const tie = item.stage === 'pk';
    if (item.round > p.round || (item.round === p.round && (tie && !pk || tie === pk && !voting))) continue;
    const label = stage(item.round, tie) + ' · 发言';
    add(label, label, item.speeches.map(x => [x.actorId, seat(x.seatNumber) + ' ' + x.displayName + '　' + x.text]),
      item.round * 4 + (tie ? 2 : 0));
  }
  for (const item of p.voteHistory ?? []) {
    const tie = item.stage === 'pk';
    if (item.round > p.round || (item.round === p.round && (!pk || tie))) continue;
    const label = stage(item.round, tie) + ' · 已公布计票';
    add(label, label, [['counts', item.counts.map(x => seat(x.seatNumber) + ' ' + x.votes + '票').join('　') || '无有效票']],
      item.round * 4 + (tie ? 3 : 1));
  }
  const seats = (ids: string[]) => p.players.filter(x => ids.includes(x.actorId)).map(x => seat(x.seatNumber)).join('、');
  const out = actors.filter(a => a.state === 'eliminated').map(a => a.actor.actorId);
  const players = actors.filter(a => a.kind === 'player');
  const live = players.filter(a => a.state !== 'eliminated');
  const moving = live.filter(a => ['running', 'ready'].includes(a.node?.status ?? '')).map(a => a.actor.actorId);
  const meOut = out.includes(p.currentViewerActorId ?? '');
  const verb = voting ? '投票' : '发言';
  const action = offline ? '同步中断' : finished ? '本局结束' : active ? '轮到你' + verb
    : model.terminal ? '本阶段已结束' : !graph ? '正在同步'
    : graph.nodes.some(n => n.node_id === 'vote_start' && n.status === 'running') ? '准备开票'
    : moving.length ? (voting ? '收票中 · 还差 ' + (model.totalTurns - model.completedTurns) + ' 席' : seats(moving) + ' 发言中')
    : actors.some(a => a.kind === 'host' && a.node?.status === 'running') ? (voting ? '主持人计票中' : '主持人汇总中') : '等待节点更新';
  const change = voting ? '重新投票，旧票作废' : '重新发言，旧发言作废';
  const now = stage(p.round, pk) + ' · ' + verb;
  const spoken = !voting && !finished && p.phase.includes('speak');
  const progress: [string, string][] = [];
  for (const id of p.turnOrder) {
    const actor = live.find(a => a.actor.actorId === id);
    if (actor?.node?.status !== 'completed') continue;
    const clue = spoken && graph && liveSpeech(actor, p.runId);
    // When the referee publishes this turn, a speech already read before
    // leaving must not become a second new clue. Keep no copy of its words.
    if (clue) seenSpeakers.push(now + '/' + id);
    progress.push([id + ':' + actor.node.attempt, seats([id]) + ' ' + (clue || '已' + verb)]);
  }
  const run = p.runId + ':' + p.attempt;
  add(run, now, [['phase', p.attempt > 1 ? change : voting ? '并行收票' : '依次发言'], ...progress]);
  add('out', '已出局', out.map(id => [id, seats([id])]));
  if (finished) add('end', '终局', [['result', '主持人已公布结果']]);
  entries.sort((a, b) => a.order === b.order ? 0 : b.order - a.order);
  const count = [...keys].filter(key => !mark?.keys.has(key)).length;
  return <div className="line" data-region="return-line">
    <div className="signal">
      <div><strong>{action}</strong>
        {meOut && <b>你已出局 · 旁观</b>}
        {pk && <span>{voting ? '平票加赛 · 存活玩家可投' : '平票加赛 · 发言席'}　{seats(p.pkCandidates ?? [])}</span>}
        {p.attempt > 1 && <span>{change}</span>}
      </div>
      {(!finished || mark) && <button type="button" disabled={!mark && (offline || !graph)} onClick={() => {
        onMark(mark ? undefined : { keys: new Set([...keys, ...seenSpeakers]), from: now });
        setAll(false);
      }}>{mark ? '回到当前' : '标记离席'}</button>}
    </div>
    <ol className="stops" aria-label="座位状态">
      {players.map(({ actor, state, node }) => {
        if (!('seatNumber' in actor)) return null;
        const self = actor.actorId === p.currentViewerActorId;
        const status = state === 'eliminated' ? '出局' : node?.status === 'completed' ? '完成'
          : moving.includes(actor.actorId) ? '当前' : '';
        return <li key={actor.actorId} data-stop={status}>
          <b>{actor.seatNumber}</b>
          <span>{self ? '你' : actor.displayName}</span>
          <small>{status || (p.turnOrder.includes(actor.actorId) ? '等待' : '旁观')}</small>
        </li>;
      })}
    </ol>
    <div className="tracks">
      <section aria-label="对局时间线">
        <h3>{mark ? '新增 ' + count + ' 项' : '对局时间线'}
          {mark && <button type="button" onClick={() => setAll(!all)}>{all ? '只看新增' : '看全部'}</button>}
        </h3>
        {mark && <p>离席标记　{mark.from}</p>}
        {!entries.length && <p>尚无新增公开记录</p>}
        {voting && !mark && !p.publicHistory.some(x => x.round === p.round && (x.stage === 'pk') === pk) &&
          <p>本阶段暂无公开发言记录</p>}
        {entries.map(item => <details key={item.id} open={Boolean(mark && !all) || item.order === Infinity || (voting && item.label === stage(p.round, pk) + ' · 发言')}>
          <summary>{item.label}</summary>
          {item.id === run && voting
            ? <div>{item.lines.join('　')}</div>
            : item.lines.map((text, i) => <div key={i}>{text}</div>)}
        </details>)}
      </section>
      <Workflow model={model} graph={graph} timeline />
    </div>
  </div>;
}