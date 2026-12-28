import React from 'react';
import type { ActorViewModel, StateMachineNode, StateMachineRunGraph, UndercoverGameViewModel } from './types';

export const statusText: Record<string, string> = {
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

export function Workflow({ model, graph, timeline, heading, region, children }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; timeline?: boolean; heading?: string; region?: string; children?: React.ReactNode }) {
  const steps = graph && workflowSteps(graph);
  const { params } = model;
  const nodeLabel = (node: StateMachineNode) => {
    if (node.node_id === 'vote_start') return '开票准备';
    const actorId = params.nodeActorMap[node.node_id];
    if (actorId === params.host.actorId) return params.phase.includes('vot') ? '主持人计票' : '主持人汇总';
    const actor = params.players.find(player => player.actorId === actorId);
    return actor ? actor.seatNumber + '号' : '协作节点';
  };
  return <section className="workflow" tabIndex={timeline ? -1 : undefined} data-region={region ?? (timeline ? 'workflow' : 'notebook-workflow')} aria-label="本轮协作流程">
    <h3>{heading ?? (timeline ? '本轮协作' : '本轮进度')}{model.terminal && model.status !== 'completed' && ' · 中断时快照'}{children}</h3>
    {graph?.nodes.length ? <ol className="flow">
      {(steps ?? [graph.nodes]).map(step => <li className="step" key={step[0].node_id} data-parallel={steps && step.length > 1 || undefined} aria-current={timeline && step.some(n => n.status === 'running' || n.status === 'ready') ? 'step' : undefined}>
        {steps && step.length > 1 && <small>并行</small>}
        <ul>{step.map(node => <li className="node" data-node-id={node.node_id} data-node-status={node.status ?? 'pending'} key={node.node_id}>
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
