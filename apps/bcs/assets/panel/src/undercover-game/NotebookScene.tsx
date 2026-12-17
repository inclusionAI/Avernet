import React, { useState } from 'react';
import { NotebookPaper } from './notebookStyle';
import { WorkflowTrack } from './WorkflowTrack';
import type { ActorViewModel, PlayerActor, StateMachineRunGraph, UndercoverGameViewModel } from './types';

type Seat = ActorViewModel & { actor: PlayerActor };

function roundLabel(round: number, pk: boolean) {
  return '第 ' + round + ' 轮' + (pk ? ' · 平票加赛' : '');
}

interface NotebookProps {
  model: UndercoverGameViewModel;
  graph?: StateMachineRunGraph;
  finished: boolean;
}

export function NotebookScene({ model, graph, finished }: NotebookProps) {
  const { params } = model;
  const seats = model.actors.filter((actor): actor is Seat => actor.kind === 'player' && 'seatNumber' in actor.actor);
  const [pins, setPins] = useState([seats[1]?.actor.actorId ?? seats[0]?.actor.actorId, seats[3]?.actor.actorId ?? seats[0]?.actor.actorId]);
  const [savedRound, setSavedRound] = useState('');
  const pk = params.phase.startsWith('pk_');
  const currentKey = params.round + (pk ? '-pk' : '-regular');
  const historyKey = (item: typeof params.publicHistory[number]) => item.round + '-' + (item.stage ?? 'regular');
  const past = params.publicHistory.filter(item => historyKey(item) !== currentKey);
  const selectedRound = past.find(item => historyKey(item) === savedRound);
  const history = selectedRound ?? params.publicHistory.find(item => historyKey(item) === currentKey);
  const label = selectedRound ? roundLabel(selectedRound.round, selectedRound.stage === 'pk') : roundLabel(params.round, pk);
  const left = seats.find(item => item.actor.actorId === pins[0]) ?? seats[0];
  const others = seats.filter(item => item !== left);
  const right = others.find(item => item.actor.actorId === pins[1]) ?? others[0];
  const spread = [left, right];
  const eliminated = seats.filter(item => item.state === 'eliminated');
  const contenders = seats.filter(item => params.pkCandidates?.includes(item.actor.actorId));
  const seatName = (item: Seat) => item.actor.seatNumber + '号 · ' + item.actor.displayName;

  return <NotebookPaper data-region="notebook" aria-label="夹页手记">
    {pk && <p className="verdict"><b>平票加赛</b>　{contenders.map(seatName).join('、')}</p>}
    {eliminated.length > 0 && <p className="verdict"><b>已出局</b>　{eliminated.map(seatName).join('、')}</p>}
    <div className="reading"><h2>双席对读</h2>
      <select aria-label="阅读轮次" value={selectedRound ? savedRound : ''} onChange={e => setSavedRound(e.target.value)}>
        <option value="">{roundLabel(params.round, pk)} · 当前</option>
        {past.map(item => <option value={historyKey(item)} key={historyKey(item)}>{roundLabel(item.round, item.stage === 'pk')}</option>)}
      </select>
    </div>
    <div className="spread">{spread.map((seat, index) => {
      if (!seat) return null;
      const entry = history?.speeches.find(speech => speech.actorId === seat.actor.actorId);
      const output = seat.latestOutput;
      // Raw speech is phase-local. Read only a completed player node from this exact speech run.
      const live = !finished && !selectedRound && params.phase.includes('speak') && graph && seat.node?.status === 'completed'
        && output && !output.pending && output.runId === params.runId && output.nodeId === seat.node.node_id
        && output.attempt === (seat.node.attempt ?? 1) ? output.text : undefined;
      const clue = entry?.text ?? live;
      const waiting = !selectedRound && !finished && params.phase.includes('speak') && params.turnOrder.includes(seat.actor.actorId);
      return <article className="leaf" key={index}>
        <label><span className="clip" aria-hidden="true" />
          <select aria-label={index === 0 ? '第一枚夹签' : '第二枚夹签'} value={seat.actor.actorId}
            onChange={e => setPins(spread.map((item, side) => side === index ? e.target.value : item?.actor.actorId))}>
            {seats.map(item => <option key={item.actor.actorId} value={item.actor.actorId}
              disabled={item === spread[1 - index]}>{seatName(item)}{item.state === 'eliminated' ? '（出局）' : ''}</option>)}
          </select>
        </label>
        {clue ? <blockquote>{clue}</blockquote>
          : <p className="empty">{waiting ? '等待本轮的公开发言。' : '本页暂无公开摘录。'}</p>}
        <small>{label}{entry ? ' · 主持人公开记录' : live ? ' · 本阶段可见发言' : ''}</small>
      </article>;
    })}</div>
    <WorkflowTrack model={model} graph={graph} region="notebook-workflow" heading="本轮进度" ariaLabel="本轮协作流程" />
  </NotebookPaper>;
}
