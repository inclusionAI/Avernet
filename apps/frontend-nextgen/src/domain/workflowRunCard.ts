import type { Block, ChatMessage } from '@tc-chat/core';
import splitMarkdown from '@tc-chat/ui/es/MarkdownRender/ThinkSplit';
import { workflowRunTagSpans } from './workflowRunCard/markdown';

export interface WorkflowRunReference {
  workflowId: string;
  runId: string;
}
export interface WorkflowRunWireReference {
  schemaVersion: 1;
  kind: 'workflow-run';
  workflowId: string;
  flowId: string;
}
// SDK Block guarantees only `type`; narrow local fields before reading or rewriting.
interface WorkflowRunTextBlock extends Block {
  type: 'text';
  content: string;
}
function isWorkflowRunTextBlock(block: Block): block is WorkflowRunTextBlock {
  return block.type === 'text' && typeof (block as Block & { content?: unknown }).content === 'string';
}

const cardMarker = Symbol('view-only-workflow-run');
export interface WorkflowRunCardBlock extends Block {
  type: 'workflow-run-card';
  reference: WorkflowRunReference;
  [cardMarker]: true;
}
function isWorkflowRunCardBlock(block: Block): block is WorkflowRunCardBlock {
  const candidate = block as Block & { [cardMarker]?: unknown; reference?: unknown };
  const reference = candidate.reference;
  if (
    candidate.type !== 'workflow-run-card' ||
    candidate[cardMarker] !== true ||
    !reference ||
    typeof reference !== 'object' ||
    Array.isArray(reference)
  )
    return false;
  const value = reference as Partial<Record<keyof WorkflowRunReference, unknown>>;
  return (
    typeof value.workflowId === 'string' &&
    value.workflowId.trim().length > 0 &&
    typeof value.runId === 'string' &&
    value.runId.trim().length > 0
  );
}
export function getProjectedWorkflowRun(block: Block): WorkflowRunReference | null {
  return isWorkflowRunCardBlock(block) ? block.reference : null;
}
export interface WorkflowRunSpan {
  start: number;
  end: number;
  reference: WorkflowRunReference;
}
export const workflowRunKey = ({ workflowId, runId }: WorkflowRunReference) => JSON.stringify([workflowId, runId]);

/** Match the SDK's thinking/body split, keeping source offsets for immutable text projection. */
function visibleTagSpans(text: string) {
  if (!text.includes('workflow.WorkflowRunCard')) return [];
  const { hasThink, remainContent } = splitMarkdown(text);
  // A streamed thinking prefix is not eligible body text before its closing delimiter arrives.
  const pending = !hasThink && /^\s*<(think|thinking)>/.exec(text);
  if (pending && !text.includes(`</${pending[1]}>`)) return [];
  const offset = text.length - remainContent.length;
  return workflowRunTagSpans(remainContent).map(({ start, end, raw }) => ({
    start: start + offset,
    end: end + offset,
    raw,
  }));
}

function parseWireTag(raw: string): WorkflowRunReference | null {
  const match = /^<AixUI component="workflow\.WorkflowRunCard">([\s\S]*)<\/AixUI>$/.exec(raw);
  if (!match) return null;
  try {
    const wire: unknown = JSON.parse(match[1]);
    if (!wire || typeof wire !== 'object' || Array.isArray(wire)) return null;
    const value = wire as Record<string, unknown>;
    if (
      value.schemaVersion !== 1 ||
      value.kind !== 'workflow-run' ||
      typeof value.workflowId !== 'string' ||
      !value.workflowId.trim() ||
      typeof value.flowId !== 'string' ||
      !value.flowId.trim()
    )
      return null;
    return { workflowId: value.workflowId, runId: value.flowId };
  } catch {
    return null;
  }
}

export function parseWorkflowRunReferences(content: string): WorkflowRunSpan[] {
  return visibleTagSpans(content).flatMap(({ start, end, raw }) => {
    const reference = parseWireTag(raw);
    return reference ? [{ start, end, reference }] : [];
  });
}

/** View only. Omit a row only if removing duplicate references left no content to render. */
export function projectWorkflowRunMessages(messages: ChatMessage[], getBlocks: (message: ChatMessage) => Block[]) {
  const seen = new Set<string>();
  const rows = new Map<string, Block[]>();
  for (const message of messages) {
    let removedReference = false;
    const blocks = getBlocks(message).flatMap((block): Block[] => {
      if (!isWorkflowRunTextBlock(block)) return [block];
      const text = block.content;
      const assistant = message.role === 'assistant';
      const spans = assistant ? visibleTagSpans(text) : workflowRunTagSpans(text);
      if (!spans.length) return [block];
      const cards: WorkflowRunCardBlock[] = [];
      let content = '',
        cursor = 0;
      for (const { start, end, raw } of spans) {
        content += text.slice(cursor, start);
        cursor = end;
        const reference = assistant ? parseWireTag(raw) : null;
        if (!reference) {
          // Unsupported reserved tags are literal, never remote SDK business cards.
          content += raw.replace(/</g, '&lt;').replace(/>/g, '&gt;');
          continue;
        }
        removedReference = true;
        const key = workflowRunKey(reference);
        if (!seen.has(key)) {
          seen.add(key);
          cards.push({ type: 'workflow-run-card', reference, [cardMarker]: true });
        }
      }
      content += text.slice(cursor);
      if (!content.trim()) return cards;
      const rewritten: WorkflowRunTextBlock = { ...block, content };
      return [rewritten, ...cards];
    });
    if (!removedReference || blocks.some((block) => !isWorkflowRunTextBlock(block) || block.content.trim())) {
      rows.set(message.id, blocks);
    }
  }
  return rows;
}

export { summarizeWorkflowRun } from '@/domain/taskEscortParity/runProgress';

export const isWorkflowRunActive = (status: string) =>
  ['pending', 'queued', 'running', 'waiting', 'blocked', 'postActionsRunning'].includes(status);

export { projectWorkflowRunCard } from './workflowRunCard/projection';
export type { WorkflowRunCardNode, WorkflowRunCardProjection } from './workflowRunCard/projection';
