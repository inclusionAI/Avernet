import React, { useRef, useState, type KeyboardEvent } from 'react';
import { Workflow, statusText } from './Workflow';
import { MosaicBoard } from './evidenceMosaicStyle';
import type { ActorViewModel, PlayerActor, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };
type Mark = 'n' | 's' | 't';
const markText: Record<Mark, string> = { n: '留白', s: '待核', t: '已核' };
const nextMark: Record<Mark, Mark> = { n: 's', s: 't', t: 'n' };

export function EvidenceMosaicScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  const { params } = model;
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
  const onTileKey = (event: KeyboardEvent<HTMLElement>, index: number) => {
    if (!seats.length) return;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') { event.preventDefault(); focusTile(index + 1); }
    else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') { event.preventDefault(); focusTile(index - 1); }
    else if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); cycleMark(index); }
    else if (event.key === 'Escape') { event.preventDefault(); focusTile(0); }
  };

  return <MosaicBoard data-region="evidence-mosaic" aria-label="证据拼图">
    <div className="mosaic-bar"><h2>证据拼图 · 公开线索</h2><select aria-label="证据轮次" value={picked ? round : ''} onChange={(event) => setRound(event.target.value)}>
      <option value="">第 {params.round} 轮{pk ? ' PK' : ''} · 当前</option>
      {past.map((entry) => <option key={keyOf(entry)} value={keyOf(entry)}>第 {entry.round} 轮{entry.stage === 'pk' ? ' PK' : ''}</option>)}
    </select></div>
    {(pk || eliminated.length > 0) && <p className="mosaic-meta">
      {pk && <><b>{voting ? 'PK 投票 · 全员并行' : 'PK 发言 · 候选席'}</b>：{contenders.map((seat) => `${seat.actor.seatNumber}号${seat.actor.displayName}`).join('、')}　</>}
      {eliminated.length > 0 && <><b>已出局</b>：{eliminated.map((seat) => `${seat.actor.seatNumber}号`).join('、')}</>}
    </p>}
    <div className="mosaic-grid" role="group" aria-label="六席公开证据">
      {seats.map((seat, index) => {
        const id = seat.actor.actorId;
        const mark = marks[id] ?? 'n';
        const out = seat.state === 'eliminated';
        const entry = history?.speeches.find((item) => item.actorId === id);
        const output = seat.latestOutput;
        const live = !finished && !picked && !voting && graph && seat.node?.status === 'completed' && output && !output.pending && output.runId === params.runId && output.nodeId === seat.node.node_id && output.attempt === (seat.node.attempt ?? 1) ? output.text : undefined;
        const text = entry?.text ?? live;
        return <article key={id} ref={(node) => { tileRefs.current[index] = node; }} className="mosaic-tile" data-seat={seat.actor.seatNumber} data-mark={mark} data-out={out || undefined} data-active={focused === index || undefined} tabIndex={0} aria-label={`${seat.actor.seatNumber}号 ${seat.actor.displayName}公开证据`} onFocus={() => setFocused(index)} onKeyDown={(event) => onTileKey(event, index)}>
          <div className="mosaic-head"><strong>{seat.actor.seatNumber}号 · {seat.actor.displayName}{pk && params.pkCandidates?.includes(id) ? ' [PK]' : ''}</strong><span className="mosaic-status">{out ? '已出局' : seat.node?.status ? (statusText[seat.node.status] ?? '待机') : '待机'}</span></div>
          <p className={text ? 'mosaic-evidence' : 'mosaic-evidence mosaic-empty'}>{text ?? (voting ? '投票阶段仅展示已公布记录。' : '暂无本轮公开发言。')}</p>
          <button type="button" className="mosaic-mark" data-mark={mark} aria-pressed={mark !== 'n'} aria-label={`${seat.actor.seatNumber}号疑点标注：${markText[mark]}`} onClick={() => cycleMark(index)}>{markText[mark]}</button>
        </article>;
      })}
    </div>
    <Workflow model={model} graph={graph} heading="协作信号" region="mosaic-workflow" />
  </MosaicBoard>;
}
