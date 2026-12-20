import React, { useState } from 'react';
import { NotebookPaper } from './notebookStyle';
import { WorkflowView, historyKey, roundData, roundLabel, seatName, seatSpeech } from './workflowView';
import type { StateMachineRunGraph, UndercoverGameViewModel } from './types';

export function NotebookScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  const { params } = model;
  const [savedRound, setSavedRound] = useState('');
  const { seats, pk, past, sel, hist, label, out, pkSeats } = roundData(model, savedRound);
  const [pins, setPins] = useState([seats[1]?.actor.actorId ?? seats[0]?.actor.actorId, seats[3]?.actor.actorId ?? seats[0]?.actor.actorId]);
  const left = seats.find(x => x.actor.actorId === pins[0]) ?? seats[0];
  const others = seats.filter(x => x !== left);
  const spread = [left, others.find(x => x.actor.actorId === pins[1]) ?? others[0]];

  return <NotebookPaper data-region="notebook" aria-label="夹页手记">
    {pk && <p className="verdict"><b>平票加赛</b>　{pkSeats.map(seatName).join('、')}</p>}
    {out.length > 0 && <p className="verdict"><b>已出局</b>　{out.map(seatName).join('、')}</p>}
    <div className="reading"><h2>双席对读</h2>
      <select aria-label="阅读轮次" value={sel ? savedRound : ''} onChange={e => setSavedRound(e.target.value)}>
        <option value="">{roundLabel(params.round, pk)} · 当前</option>
        {past.map(r => <option value={historyKey(r)} key={historyKey(r)}>{roundLabel(r.round, r.stage === 'pk')}</option>)}
      </select>
    </div>
    <div className="spread">{spread.map((seat, i) => {
      if (!seat) return null;
      const entry = hist?.speeches.find(s => s.actorId === seat.actor.actorId);
      const live = seatSpeech(seat, params, graph, finished, Boolean(sel));
      const clue = entry?.text ?? live;
      const waiting = !sel && !finished && params.phase.includes('speak') && params.turnOrder.includes(seat.actor.actorId);
      return <article className="leaf" key={i}>
        <label><span className="clip" aria-hidden="true" />
          <select aria-label={i === 0 ? '第一枚夹签' : '第二枚夹签'} value={seat.actor.actorId}
            onChange={e => setPins(spread.map((x, side) => side === i ? e.target.value : x?.actor.actorId))}>
            {seats.map(x => <option key={x.actor.actorId} value={x.actor.actorId}
              disabled={x === spread[1 - i]}>{seatName(x)}{x.state === 'eliminated' ? '（出局）' : ''}</option>)}
          </select>
        </label>
        {clue ? <blockquote>{clue}</blockquote> : <p className="empty">{waiting ? '等待本轮的公开发言。' : '本页暂无公开摘录。'}</p>}
        <small>{label}{entry ? ' · 主持人公开记录' : live ? ' · 本阶段可见发言' : ''}</small>
      </article>;
    })}</div>
    <WorkflowView model={model} graph={graph} />
  </NotebookPaper>;
}
