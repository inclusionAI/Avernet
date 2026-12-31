import React, { useRef, useState, type KeyboardEvent } from 'react';
import { Workflow, statusText } from './Workflow';
import type { ActorViewModel, PlayerActor, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };
type Mark = 'n' | 's' | 't';
type Variant = 'ledger' | 'mosaic';
const markText: Record<Variant, Record<Mark, string>> = {
  ledger: { n: '标注疑点', s: '可疑', t: '可信' },
  mosaic: { n: '留白', s: '待核', t: '已核' },
};
const nextMark: Record<Mark, Mark> = { n: 's', s: 't', t: 'n' };

export function EvidenceGrid({ model, graph, finished, variant }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean; variant: Variant }) {
  const { params } = model;
  const mosaic = variant === 'mosaic';
  const seats = model.actors.filter((actor): actor is Seat => actor.kind === 'player' && 'seatNumber' in actor.actor);
  const [marks, setMarks] = useState<Record<string, Mark>>({});
  const [round, setRound] = useState('');
  const [focused, setFocused] = useState(0);
  const tileRefs = useRef<Array<HTMLElement | null>>([]);
  const pk = params.phase.startsWith('pk_');
  const voting = params.phase.includes('vot');
  const currentKey = `${params.round}-${pk ? 'pk' : 'regular'}`;
  const keyOf = (history: (typeof params.publicHistory)[number]) => `${history.round}-${history.stage ?? 'regular'}`;
  const past = params.publicHistory.filter((history) => keyOf(history) !== currentKey);
  const picked = past.find((history) => keyOf(history) === round);
  const history = picked ?? params.publicHistory.find((entry) => keyOf(entry) === currentKey);
  const contenders = seats.filter((seat) => params.pkCandidates?.includes(seat.actor.actorId));
  const eliminated = seats.filter((seat) => seat.state === 'eliminated');
  const cycleMark = (index: number) => {
    const id = seats[index]?.actor.actorId;
    if (!id) return;
    setFocused(index);
    setMarks((previous) => ({ ...previous, [id]: nextMark[previous[id] ?? 'n'] }));
  };
  const focusTile = (index: number) => {
    const next = (index + seats.length) % seats.length;
    setFocused(next);
    tileRefs.current[next]?.focus();
  };
  const onKey = (event: KeyboardEvent<HTMLElement>, index?: number) => {
    if (!seats.length) return;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault();
      if (mosaic) focusTile((index ?? focused) + 1); else setFocused((value) => (value + 1) % seats.length);
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (mosaic) focusTile((index ?? focused) - 1); else setFocused((value) => (value - 1 + seats.length) % seats.length);
    } else if (event.key === 'Enter' || event.key === ' ') {
      if (mosaic) { event.preventDefault(); cycleMark(index ?? focused); }
    } else if (event.key === 'Escape') {
      event.preventDefault();
      if (mosaic) focusTile(0); else setFocused(0);
    }
  };
  const title = mosaic ? '证据拼图 · 公开线索' : '证词台账 · 仅存内存笔记';
  const selectLabel = mosaic ? '证据轮次' : '台账轮次';
  const groupLabel = mosaic ? '六席公开证据' : '六席证词台账';
  const pkVote = mosaic ? 'PK 投票 · 全员并行' : 'PK 投票（全员存活可投，限候选）';
  const pkSpeak = mosaic ? 'PK 发言 · 候选席' : 'PK 发言（仅候选）';
  return <>
    <div className="bar"><h2>{title}</h2><select aria-label={selectLabel} value={picked ? round : ''} onChange={(event) => setRound(event.target.value)}>
      <option value="">第 {params.round} 轮{pk ? ' PK' : ''} · 当前</option>
      {past.map((entry) => <option key={keyOf(entry)} value={keyOf(entry)}>第 {entry.round} 轮{entry.stage === 'pk' ? ' PK' : ''}</option>)}
    </select></div>
    {(pk || eliminated.length > 0) && <p className="meta">
      {pk && <><b>{voting ? pkVote : pkSpeak}</b>：{contenders.map((seat) => `${seat.actor.seatNumber}号${seat.actor.displayName}`).join('、')}　</>}
      {eliminated.length > 0 && <><b>已出局</b>：{eliminated.map((seat) => `${seat.actor.seatNumber}号`).join('、')}</>}
    </p>}
    <div className="g" onKeyDown={mosaic ? undefined : (event) => onKey(event)} role="group" aria-label={groupLabel}>
      {seats.map((seat, index) => {
        const id = seat.actor.actorId;
        const mark = marks[id] ?? 'n';
        const out = seat.state === 'eliminated';
        const entry = history?.speeches.find((item) => item.actorId === id);
        const output = seat.latestOutput;
        const live = !finished && !picked && !voting && graph && seat.node?.status === 'completed' && output && !output.pending && output.runId === params.runId && output.nodeId === seat.node.node_id && output.attempt === (seat.node.attempt ?? 1) ? output.text : undefined;
        const text = entry?.text ?? live;
        return <article key={id} ref={(node) => { tileRefs.current[index] = node; }} className="c" data-seat={seat.actor.seatNumber} data-m={mark} data-o={out || undefined} data-out={mosaic && out || undefined} data-mark={mark} tabIndex={mosaic ? 0 : undefined} onFocus={mosaic ? () => setFocused(index) : undefined} onKeyDown={mosaic ? (event) => onKey(event, index) : undefined}>
          <div className="head"><strong>{seat.actor.seatNumber}号 · {seat.actor.displayName}{pk && params.pkCandidates?.includes(id) ? ' [PK]' : ''}</strong><span className="mu">{out ? '已出局' : seat.node?.status ? (statusText[seat.node.status] ?? '待机') : '待机'}</span></div>
          <p className={text ? 'q' : 'mu'}>{text ?? (voting ? '投票阶段仅展示已公布记录。' : '暂无本轮公开发言。')}</p>
          <button type="button" className="mk" data-m={mark} data-mark={mark} aria-pressed={mark !== 'n'} aria-label={`${seat.actor.seatNumber}号疑点标注：${markText[variant][mark]}`} onClick={() => cycleMark(index)}>{markText[variant][mark]}</button>
        </article>;
      })}
    </div>
    <Workflow model={model} graph={graph} heading={mosaic ? '协作信号' : undefined} region={mosaic ? 'mosaic-workflow' : undefined} />
  </>;
}
