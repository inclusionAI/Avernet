import React, { useState } from 'react';
import { NotebookPaper } from './notebookStyle';
import type { ActorViewModel, PlayerActor, StateMachineNode, StateMachineRunGraph, UndercoverGameViewModel } from './types';

const statusText: Record<string, string> = {
  pending: '等候', ready: '已就绪', running: '进行中', completed: '已完成',
  failed: '失败', aborted: '已中止', cancelled: '已取消', retry_scheduled: '等待重试', skipped: '已跳过',
};

// A column contains nodes that can execute together after every predecessor has finished.
// If topology is missing or cyclic, list the reported nodes without implying a sequence.
function workflowSteps(graph: StateMachineRunGraph): StateMachineNode[][] | undefined {
  if (!graph.edges?.length) return undefined;
  const remaining = new Map(graph.nodes.map(node => [node.node_id, node]));
  const predecessors = new Map(graph.nodes.map(node => [node.node_id, new Set<string>()]));
  for (const { source, target } of graph.edges) {
    if (!remaining.has(source) || !remaining.has(target)) return undefined;
    predecessors.get(target)!.add(source);
  }
  const steps: StateMachineNode[][] = [];
  while (remaining.size) {
    const step = [...remaining.values()].filter(node =>
      [...predecessors.get(node.node_id)!].every(parent => !remaining.has(parent)));
    if (!step.length) return undefined;
    steps.push(step);
    for (const node of step) remaining.delete(node.node_id);
  }
  return steps;
}

export function Workflow({ model, graph, timeline }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; timeline?: boolean }) {
  const steps = graph && workflowSteps(graph);
  const { params } = model;
  const nodeLabel = (node: StateMachineNode) => {
    if (node.node_id === 'vote_start') return '开票准备';
    const actorId = params.nodeActorMap[node.node_id];
    if (actorId === params.host.actorId) return params.phase.includes('vot') ? '主持人计票' : '主持人汇总';
    const actor = params.players.find(player => player.actorId === actorId);
    return actor ? actor.seatNumber + '号' : '协作节点';
  };
  return <section className="workflow" data-region={timeline ? 'workflow' : 'notebook-workflow'} aria-label="本轮协作流程">
    <h3>{timeline ? '本轮协作' : '本轮进度'}</h3>
    {graph?.nodes.length ? <ol className="flow">
      {(steps ?? [graph.nodes]).map(step => <li className="step" key={step[0].node_id}>
        {steps && step.length > 1 && <small>并行</small>}
        <ul>{step.map(node => <li className="node" data-node-id={timeline ? node.node_id : undefined} data-node-status={node.status ?? 'pending'} key={node.node_id}>
          <b>{nodeLabel(node)}</b>
          <span>{statusText[node.status ?? 'pending'] ?? '未知状态'}</span>
          {timeline && node.attempt != null && node.attempt > 0 && <small>重试 {node.attempt}</small>}
        </li>)}</ul>
      </li>)}
    </ol> : <p>等待当前运行的节点状态。</p>}
    {steps && graph && <details className="dependencies">
      <summary>查看节点依赖</summary>
      <ul>{graph.nodes.map(target => {
        const inputs = graph.edges?.filter(edge => edge.target === target.node_id).map(edge => edge.source);
        const parents = graph.nodes.filter(node => inputs?.includes(node.node_id));
        return parents.length > 0 && <li key={target.node_id}>{parents.map(nodeLabel).join('、')} → {nodeLabel(target)}</li>;
      })}</ul>
    </details>}
  </section>;
}

// Only the current speech run may expose a completed node's phase-local text.
export function liveSpeech(seat: ActorViewModel, runId: string) {
  const output = seat.latestOutput;
  return seat.node?.status === 'completed' && output && !output.pending &&
    output.runId === runId && output.nodeId === seat.node.node_id &&
    output.attempt === (seat.node.attempt ?? 1) ? output.text : undefined;
}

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
      const live = !finished && !selectedRound && params.phase.includes('speak') && graph
        ? liveSpeech(seat, params.runId) : undefined;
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
    <Workflow model={model} graph={graph} />
  </NotebookPaper>;
}
