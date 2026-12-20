import React from 'react';
import type { ActorViewModel, PlayerActor, StateMachineNode, StateMachineRunGraph, UndercoverGamePanelParams, UndercoverGameViewModel } from './types';

export type SeatActor = ActorViewModel & { actor: PlayerActor };

const WF: Record<string, [string, string, string]> = {
  pending: ['等候', '○ 等待', ''], ready: ['已就绪', '★ 待行动', 'y'], running: ['进行中', '▶ 进行中', 'c'], completed: ['已完成', '✓ 已完成', 'g'],
  failed: ['失败', '▲ 失败', 'r'], aborted: ['已中止', '✕ 已中止', 'r'], cancelled: ['已取消', '✕ 已取消', 'r'], retry_scheduled: ['等待重试', '↻ 重试中', 'y'], skipped: ['已跳过', '⊘ 已跳过', ''],
};

export function workflowSteps(graph: StateMachineRunGraph): StateMachineNode[][] | undefined {
  if (!graph.edges?.length) return undefined;
  const rem = new Map(graph.nodes.map(n => [n.node_id, n]));
  const pred = new Map(graph.nodes.map(n => [n.node_id, new Set<string>()]));
  for (const { source, target } of graph.edges) {
    if (!rem.has(source) || !rem.has(target)) return undefined;
    pred.get(target)!.add(source);
  }
  const steps: StateMachineNode[][] = [];
  while (rem.size) {
    const step = [...rem.values()].filter(n => [...pred.get(n.node_id)!].every(p => !rem.has(p)));
    if (!step.length) return undefined;
    steps.push(step);
    for (const n of step) rem.delete(n.node_id);
  }
  return steps;
}

export function nodeLabel(node: StateMachineNode, params: UndercoverGamePanelParams, a11y?: boolean): string {
  if (node.node_id === 'vote_start') return a11y ? '开启投票' : '开票准备';
  const id = params.nodeActorMap[node.node_id];
  if (id === params.host.actorId) return params.phase.includes('vot') ? '主持人计票' : '主持人汇总';
  const p = params.players.find(x => x.actorId === id);
  return p ? `${p.seatNumber}号` : '流程步骤';
}

export const roundLabel = (r: number, pk: boolean) => `第 ${r} 轮${pk ? ' · 平票加赛' : ''}`;
export const historyKey = (r: { round: number; stage?: string }) => `${r.round}-${r.stage ?? 'regular'}`;
export const seatName = (s: SeatActor) => `${s.actor.seatNumber}号 · ${s.actor.displayName}`;

export function roundData(model: UndercoverGameViewModel, saved: string) {
  const { params } = model;
  const seats = model.actors.filter((a): a is SeatActor => a.kind === 'player' && 'seatNumber' in a.actor);
  const pk = params.phase.startsWith('pk_');
  const cur = `${params.round}-${pk ? 'pk' : 'regular'}`;
  const past = params.publicHistory.filter(r => historyKey(r) !== cur);
  const sel = past.find(r => historyKey(r) === saved);
  const hist = sel ?? params.publicHistory.find(r => historyKey(r) === cur);
  const label = sel ? roundLabel(sel.round, sel.stage === 'pk') : roundLabel(params.round, pk);
  const out = seats.filter(s => s.state === 'eliminated');
  const pkSeats = seats.filter(s => params.pkCandidates?.includes(s.actor.actorId));
  return { seats, pk, past, sel, hist, label, out, pkSeats };
}

export function seatSpeech(
  seat: SeatActor, params: UndercoverGamePanelParams, graph: StateMachineRunGraph | undefined,
  finished: boolean, selectedRound: boolean,
) {
  const out = seat.latestOutput;
  return !finished && !selectedRound && !params.phase.toLowerCase().includes('vot') && params.phase.includes('speak')
    && graph && seat.node?.status === 'completed' && out && !out.pending
    && out.runId === params.runId && out.nodeId === seat.node.node_id && out.attempt === (seat.node.attempt ?? 1)
    ? out.text : undefined;
}

export function WorkflowView({ model, graph, a11y }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; a11y?: boolean }) {
  const steps = graph && workflowSteps(graph);
  const { params } = model;
  const par = Boolean(steps?.some(s => s.length > 1));
  return <section className="workflow" data-region={a11y ? 'accessible-workflow' : 'notebook-workflow'} aria-label={a11y ? '本轮实时流程' : '本轮协作流程'}>
    <div className="bar">
      <h3>{a11y ? '本轮流程' : '本轮进度'}</h3>
      {a11y && steps && <span className="tag" data-t={par ? 'c' : undefined}>{par ? '同时投票 → 主持人计票' : '按顺序发言'}</span>}
    </div>
    {graph?.nodes.length ? <ol className="flow">
      {(steps ?? [graph.nodes]).map((step) => {
        const isPar = Boolean(steps && step.length > 1);
        const active = a11y && step.some(n => n.status === 'running' || n.status === 'ready');
        return <li className="step" key={step[0].node_id} data-parallel={isPar || undefined} aria-current={active ? 'step' : undefined}>
          {isPar && <small>{a11y ? `同时投票（${step.length}人）` : '并行'}</small>}
          <ul>{step.map(n => {
            const st = n.status ?? 'pending';
            const [nbTxt, a11yTxt, tone] = WF[st] ?? ['未知', '? 未知', ''];
            return <li className="node" data-node-id={n.node_id} data-node-status={st} data-t={tone || undefined} key={n.node_id}>
              <b>{nodeLabel(n, params, a11y)}</b>
              <span>{a11y ? a11yTxt : nbTxt}</span>
            </li>;
          })}</ul>
        </li>;
      })}
    </ol> : <p>等待当前流程状态。</p>}
    {steps && graph && <details className="dependencies">
      <summary>{a11y ? '查看先后顺序' : '查看节点依赖'}</summary>
      <ul>{graph.nodes.map(t => {
        const ins = graph.edges?.filter(e => e.target === t.node_id).map(e => e.source);
        const ps = graph.nodes.filter(n => ins?.includes(n.node_id));
        return ps.length > 0 && <li key={t.node_id}>{ps.map(n => nodeLabel(n, params, a11y)).join('、')} → {nodeLabel(t, params, a11y)}</li>;
      })}</ul>
    </details>}
  </section>;
}
