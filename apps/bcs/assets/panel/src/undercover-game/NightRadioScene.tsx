import React, { useState, type KeyboardEvent } from 'react';
import { NightRadioShell } from './nightRadioStyle';
import { WorkflowTrack } from './WorkflowTrack';
import { primaryOutputActor, stateLabels } from './visualState';
import type { ActorViewModel, PlayerActor, PlayerState, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };
const pad = (value: number) => String(value).padStart(2, '0');

export function NightRadioScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  const { params } = model;
  const seats = model.actors.filter((actor): actor is Seat => actor.kind === 'player' && 'seatNumber' in actor.actor);
  const [pinned, setPinned] = useState<string>();
  const voting = params.phase.toLowerCase().includes('vot');
  const pk = params.phase.startsWith('pk_');
  const active = primaryOutputActor(model.actors) ?? params.currentViewerActorId;
  const selected = seats.find(seat => seat.actor.actorId === pinned)
    ?? seats.find(seat => seat.actor.actorId === ((voting && params.currentViewerActorId) || active))
    ?? seats[0];
  const eliminated = seats.filter(seat => seat.state === 'eliminated');
  const name = (seat: Seat) => `${seat.actor.seatNumber}号 · ${seat.actor.displayName}`;
  const stateText = (seat: Seat) => stateLabels[seat.state as PlayerState] ?? seat.state;
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement | null;
    if (event.altKey || event.ctrlKey || event.metaKey || !seats.length
      || (target && (target.isContentEditable || /INPUT|TEXTAREA|SELECT/.test(target.tagName)))) return;
    const key = event.key;
    const current = Math.max(0, seats.findIndex(seat => seat.actor.actorId === selected?.actor.actorId));
    const next = /^[1-9]$/.test(key) ? Number(key) - 1
      : key === 'ArrowRight' || key === 'ArrowDown' ? (current + 1) % seats.length
      : key === 'ArrowLeft' || key === 'ArrowUp' ? (current - 1 + seats.length) % seats.length : -1;
    if (next < 0 || next >= seats.length) return;
    event.preventDefault();
    setPinned(seats[next].actor.actorId);
  };

  let clue: string | undefined;
  if (selected) {
    const output = selected.latestOutput;
    // Raw speech is phase-local. Read only a completed player node from this exact speech run.
    const live = !finished && params.phase.includes('speak') && graph && selected.node?.status === 'completed'
      && output && !output.pending && output.runId === params.runId && output.nodeId === selected.node.node_id
      && output.attempt === (selected.node.attempt ?? 1);
    clue = live ? output.text
      : params.publicHistory.flatMap(item => item.speeches).reverse().find(item => item.actorId === selected.actor.actorId)?.text;
  }
  const empty = finished ? '已结束。'
    : selected?.state === 'eliminated' ? '已出局。'
    : voting ? '仅公开线索。'
    : selected && params.phase.includes('speak') && params.turnOrder.includes(selected.actor.actorId)
      ? '等待发言。' : '暂无摘录。';

  return <NightRadioShell data-region="radio" onKeyDown={keys}>
    <div className="radio-top">
      <div className="dial">{pad(selected?.actor.seatNumber ?? params.round)}</div>
      <div>
        <h2>夜航电台</h2>
        <p>{finished ? 'OFF AIR' : voting ? 'VOTE' : 'ON AIR'} · FM {pad(params.round)}.{pad(selected?.actor.seatNumber ?? 1)} · {pk ? '平票加赛' : voting ? '投票' : '发言'}</p>
      </div>
    </div>
    {pk && <p className="banner">平票加赛 · {seats.filter(seat => params.pkCandidates?.includes(seat.actor.actorId)).map(name).join('、')}</p>}
    {eliminated.length > 0 && <p className="banner out">已出局 · {eliminated.map(name).join('、')}</p>}
    {voting && <p className="hint">票向保密 · 仅显示公开线索与投票状态。</p>}
    <div className="radio-console">
      <nav className="channels">
        {seats.map(seat => <button type="button" className="channel" key={seat.actor.actorId}
          aria-pressed={seat.actor.actorId === selected?.actor.actorId} data-seat={seat.actor.seatNumber} data-state={seat.state}
          onClick={() => setPinned(seat.actor.actorId)}>
          {`${seat.actor.seatNumber}号 · ${seat.actor.displayName}
${stateText(seat)}`}
        </button>)}
      </nav>
      <section className="receiver" data-region="radio-channel" data-channel-seat={selected?.actor.seatNumber}>
        {selected && <>
          <h3>{name(selected)}</h3>
          {clue ? <blockquote className="clue">{clue}</blockquote> : <p className="empty">{empty}</p>}
        </>}
      </section>
    </div>
    <WorkflowTrack model={model} graph={graph} region="radio-workflow" heading="信号中继链" ariaLabel="本轮协作流程" />
  </NightRadioShell>;
}
