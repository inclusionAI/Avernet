import React, { useState, type KeyboardEvent } from 'react';
import { Workflow, statusText } from './NotebookScene';
import { LedgerBoard } from './tribunalLedgerStyle';
import type { ActorViewModel, PlayerActor, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };
type Mark = 'n' | 's' | 't';
const ML: Record<Mark, string> = { n: '标注疑点', s: '可疑', t: '可信' };
const NM: Record<Mark, Mark> = { n: 's', s: 't', t: 'n' };

export function TribunalLedgerScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  const { params } = model;
  const seats = model.actors.filter((a): a is Seat => a.kind === 'player' && 'seatNumber' in a.actor);
  const [marks, setMarks] = useState<Record<string, Mark>>({});
  const [round, setRound] = useState('');
  const [fi, setFi] = useState(0);
  const pk = params.phase.startsWith('pk_');
  const voting = params.phase.includes('vot');
  const curKey = `${params.round}-${pk ? 'pk' : 'regular'}`;
  const keyOf = (r: (typeof params.publicHistory)[number]) => `${r.round}-${r.stage ?? 'regular'}`;
  const past = params.publicHistory.filter((r) => keyOf(r) !== curKey);
  const picked = past.find((r) => keyOf(r) === round);
  const hist = picked ?? params.publicHistory.find((r) => keyOf(r) === curKey);
  const contenders = seats.filter((s) => params.pkCandidates?.includes(s.actor.actorId));
  const outSeats = seats.filter((s) => s.state === 'eliminated');
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!seats.length) return;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') { e.preventDefault(); setFi((i) => (i + 1) % seats.length); }
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') { e.preventDefault(); setFi((i) => (i - 1 + seats.length) % seats.length); }
    else if (e.key === 'Escape') setFi(0);
  };

  return (
    <LedgerBoard data-region="tribunal-ledger" aria-label="裁决台账">
      <div className="bar">
        <h2>证词台账 · 仅存内存笔记</h2>
        <select aria-label="台账轮次" value={picked ? round : ''} onChange={(e) => setRound(e.target.value)}>
          <option value="">第 {params.round} 轮{pk ? ' PK' : ''} · 当前</option>
          {past.map((r) => <option key={keyOf(r)} value={keyOf(r)}>第 {r.round} 轮{r.stage === 'pk' ? ' PK' : ''}</option>)}
        </select>
      </div>
      {(pk || outSeats.length > 0) && (
        <p className="meta">
          {pk && <><b>{voting ? 'PK 投票（全员存活可投，限候选）' : 'PK 发言（仅候选）'}</b>：{contenders.map((s) => `${s.actor.seatNumber}号${s.actor.displayName}`).join('、')}　</>}
          {outSeats.length > 0 && <><b>已出局</b>：{outSeats.map((s) => `${s.actor.seatNumber}号`).join('、')}</>}
        </p>
      )}
      <div className="g" onKeyDown={onKey} role="group" aria-label="六席证词台账">
        {seats.map((s, idx) => {
          const id = s.actor.actorId;
          const m = marks[id] ?? 'n';
          const out = s.state === 'eliminated';
          const entry = hist?.speeches.find((x) => x.actorId === id);
          const ev = s.latestOutput;
          const live = !finished && !picked && !voting && graph && s.node?.status === 'completed'
            && ev && !ev.pending && ev.runId === params.runId && ev.nodeId === s.node.node_id
            && ev.attempt === (s.node.attempt ?? 1) ? ev.text : undefined;
          const text = entry?.text ?? live;
          return (
            <article key={id} className="c" data-seat={s.actor.seatNumber} data-m={m} data-o={out || undefined} data-a={fi === idx || undefined}>
              <div className="head">
                <strong>{s.actor.seatNumber}号 · {s.actor.displayName}{pk && params.pkCandidates?.includes(id) ? ' [PK]' : ''}</strong>
                <span className="mu">{out ? '已出局' : s.node?.status ? (statusText[s.node.status] ?? '待机') : '待机'}</span>
              </div>
              {text ? <p className="q">{text}</p> : <p className="mu">{voting ? '投票阶段仅展示已公布记录。' : '暂无本轮公开发言。'}</p>}
              <button type="button" className="mk" data-m={m} aria-pressed={m !== 'n'} aria-label={`${s.actor.seatNumber}号疑点标注：${ML[m]}`} onClick={() => { setFi(idx); setMarks((p) => ({ ...p, [id]: NM[p[id] ?? 'n'] })); }}>{ML[m]}</button>
            </article>
          );
        })}
      </div>
      <Workflow model={model} graph={graph} />
    </LedgerBoard>
  );
}
