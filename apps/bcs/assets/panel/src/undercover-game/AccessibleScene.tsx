import React, { useRef, useState, type KeyboardEvent } from 'react';
import { Workflow, liveSpeech } from './Workflow';
import type { ActorViewModel, PlayerActor, PlayerState, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };

const ST: Record<PlayerState, [string, string]> = {
  waiting: ['○ 等待发言', ''], action_required: ['★ 轮到你', 'y'], active_speech: ['▶ 发言中', 'c'],
  completed_speech: ['✓ 已发言', 'g'], waiting_for_vote: ['◇ 待投票', ''], voted: ['■ 已投票', 'g'],
  eliminated: ['✕ 已出局', 'r'], retrying: ['↻ 待重试', 'y'], error: ['▲ 异常', 'r'],
};

const roundLabel = (r: number, pk: boolean) => `第 ${r} 轮${pk ? ' · 平票加赛' : ''}`;
const historyKey = (r: { round: number; stage?: string }) => `${r.round}-${r.stage ?? 'regular'}`;
const seatName = (s: Seat) => `${s.actor.seatNumber}号 · ${s.actor.displayName}`;

export function AccessibleScene({ model, graph, finished, showHostOutput, onOpen }: {
  model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean; showHostOutput: boolean;
  onOpen: (actorId: string, type: 'select-actor' | 'select-bubble', element: HTMLElement) => void;
}) {
  const { params } = model;
  const seats = model.actors.filter((a): a is Seat => a.kind === 'player' && 'seatNumber' in a.actor);
  const host = model.actors.find(a => a.kind === 'host');
  const [saved, setSaved] = useState('');
  const refs = useRef<Array<HTMLButtonElement | null>>([]);
  const pk = params.phase.startsWith('pk_');
  const voting = params.phase.toLowerCase().includes('vot');
  const cur = `${params.round}-${pk ? 'pk' : 'regular'}`;
  const past = params.publicHistory.filter(r => historyKey(r) !== cur);
  const sel = past.find(r => historyKey(r) === saved);
  const hist = sel ?? params.publicHistory.find(r => historyKey(r) === cur);
  const label = sel ? roundLabel(sel.round, sel.stage === 'pk') : roundLabel(params.round, pk);
  const out = seats.filter(s => s.state === 'eliminated');
  const pkSeats = seats.filter(s => params.pkCandidates?.includes(s.actor.actorId));
  const compactVote = voting && !sel && !finished;
  const meOut = out.some(s => s.actor.actorId === params.currentViewerActorId);

  const onKey = (i: number, e: KeyboardEvent<HTMLButtonElement>) => {
    const n = seats.length;
    const d = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? (i + 1) % n
      : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? (i - 1 + n) % n
      : e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : -1;
    if (d >= 0) { e.preventDefault(); refs.current[d]?.focus(); }
  };

  return <div className="hc" data-region="accessible-room" aria-label="无障碍高对比大字视图">
    {pk && <p className="bn" data-t="p" role="status"><b>⚡ 平票加赛 PK</b>：{pkSeats.map(seatName).join('、')}</p>}
    {meOut ? <p className="bn" data-t="r" role="status"><b>✕ 你已出局 · 观战模式</b></p>
      : out.length > 0 && <p className="bn" data-t="r"><b>✕ 已出局</b>：{out.map(seatName).join('、')}</p>}
    {finished && <p className="bn" data-t="g" role="status"><b>★ 本局已结束</b>：点击下方「查看终局」重温主持人复盘。</p>}
    {host?.latestOutput && showHostOutput && (
      <button type="button" className="bn hb" data-t="c" onClick={e => onOpen(host.actor.actorId, 'select-bubble', e.currentTarget)} aria-label="查看主持人完整播报">
        <b>📣 主持人公开播报</b><span>{host.latestOutput.text}</span>
      </button>
    )}
    <Workflow model={model} graph={graph} timeline>
      {graph?.nodes.length ? <span className="tag" data-t={voting ? 'c' : undefined}>{voting ? '同时投票 → 主持人计票' : '按顺序发言'}</span> : null}
    </Workflow>
    <section role="region" aria-label="玩家座位与公开发言">
      <div className="bar">
        <div>
          <h2>玩家座位 · {seats.length}席</h2>
          {compactVote && <small className="priv">🔒 投票进行中，票向与未公开内容严格保密</small>}
        </div>
        <select aria-label="查看轮次" value={sel ? saved : ''} onChange={e => setSaved(e.target.value)}>
          <option value="">{roundLabel(params.round, pk)} · 当前</option>
          {past.map(r => <option key={historyKey(r)} value={historyKey(r)}>{roundLabel(r.round, r.stage === 'pk')}</option>)}
        </select>
      </div>
      <div className="seats" data-region="accessible-seats" role="group" aria-label="座位列表">
        {seats.map((s, i) => {
          const p = s.actor;
          const me = p.actorId === params.currentViewerActorId;
          const isPk = Boolean(params.pkCandidates?.includes(p.actorId));
          const votingNow = voting && !finished && s.state === 'waiting_for_vote' && s.node?.status === 'running';
          const [bg, tone] = votingNow ? ['▶ 投票中', 'c'] : ST[s.state as PlayerState] ?? ST.waiting;
          const entry = hist?.speeches.find(x => x.actorId === p.actorId);
          const live = !finished && !sel && !voting && params.phase.includes('speak') && graph ? liveSpeech(s, params.runId) : undefined;
          const clue = entry?.text ?? live;
          const hint = s.state === 'eliminated' ? '已出局，保留原座位。'
            : !sel && !finished && params.turnOrder.includes(p.actorId) ? '等待发言…' : '本轮暂无公开记录。';
          return <button key={p.actorId} ref={el => { refs.current[i] = el; }} type="button" className="seat"
            data-actor-id={p.actorId} data-player-state={s.state} data-t={tone || undefined}
            data-pk-candidate={isPk || undefined}
            aria-label={`${seatName(s)}${me ? '（你）' : ''}，${bg}${isPk ? '，PK' : ''}`}
            onKeyDown={e => onKey(i, e)} onClick={e => onOpen(p.actorId, 'select-actor', e.currentTarget)}>
            <div className="top">
              <span className="who"><i className="num" aria-hidden="true">{p.seatNumber}</i><b>{p.displayName}{me && p.displayName !== '你' ? '（你）' : ''}</b></span>
              <span className="tags">{isPk && <span className="bg" data-t="p">⚡ PK</span>}<span className="bg" data-t={tone || undefined}>{bg}</span></span>
            </div>
            {!compactVote && <>
              <p className={clue ? 'clue' : 'clue e'}>{clue ?? hint}</p>
              <small>{label}{entry ? ' · 公开记录' : live ? ' · 本轮可见' : ''}</small>
            </>}
          </button>;
        })}
      </div>
    </section>
    <p className="kbd">键盘操作：Tab 切换区域 · 方向键选座 · Enter 查看或确认 · Esc 取消或关闭</p>
  </div>;
}
