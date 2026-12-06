import {
  getProjectedWorkflowRun,
  parseWorkflowRunReferences,
  projectWorkflowRunMessages,
  summarizeWorkflowRun,
  type WorkflowRunCardBlock,
} from '@/domain/workflowRunCard';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';
import type { Block, ChatMessage, TextBlock } from '@tc-chat/core';

const reference = { workflowId: 'wf', runId: 'run' };
const tag = (flowId = 'run', metadata: { note?: string } = {}) =>
  `<AixUI component="workflow.WorkflowRunCard">${JSON.stringify({
    ...metadata,
    schemaVersion: 1,
    kind: 'workflow-run',
    workflowId: 'wf',
    flowId,
  })}</AixUI>`;
const message = (id: string, content: string, role = 'assistant', extra: Block[] = []) =>
  ({
    id,
    role,
    content,
    blocks: [{ type: 'text', content }, ...extra],
  } as ChatMessage);

test('accepts only the complete, exact v1 wire component and maps flowId to runId', () => {
  const text = `**before**\n${tag()}\nafter`;
  const [span] = parseWorkflowRunReferences(text);
  expect(span.reference).toEqual(reference);
  expect(text.slice(span.start, span.end)).toBe(tag());
  for (const invalid of [
    tag().replace('WorkflowRunCard', 'WorkflowRunCardExtra'),
    tag().replace('AixUI', 'aixui'),
    tag().replace('schemaVersion":1', 'schemaVersion":2'),
    tag().replace('workflow-run', 'human-card'),
    tag().replace('flowId', 'runId'),
    tag().replace('"wf"', '""'),
    tag().slice(0, -8),
    '{"workflowId":"wf","flowId":"run"}',
    '工作流 wf 运行 run 已成功',
  ])
    expect(parseWorkflowRunReferences(invalid)).toEqual([]);
});

test.each([
  (s: string) => `\`${s}\``,
  (s: string) => `\`\`${s}\`\``,
  (s: string) => `\`\`\`json\n${s}\n\`\`\``,
  (s: string) => `~~~xml\n${s}\n~~~`,
  (s: string) => `> \`\`\`xml\n> ${s}\n> \`\`\``,
  (s: string) => `    ${s}`,
  (s: string) => `\\${s}`,
])('does not interpret Markdown code/examples (%#)', (wrap) => {
  expect(parseWorkflowRunReferences(wrap(tag()))).toEqual([]);
  expect(parseWorkflowRunReferences(`${wrap(tag())}\n\n${tag('real')}`).map((v) => v.reference.runId)).toEqual([
    'real',
  ]);
});

test.each([
  ['self-closing', '<AixUI component="workflow.WorkflowRunCard" />'],
  ['missing closing tag', tag('partial').replace('</AixUI>', '')],
  ['truncated JSON string', '<AixUI component="workflow.WorkflowRunCard">{"note":"unfinished'],
  ['unfinished opening tag', '<AixUI component="workflow.WorkflowRunCard"'],
])('recovers the adjacent valid card after a reserved tag (%s)', (_label, reserved) => {
  const real = tag('after');
  const start = reserved.length;
  expect(parseWorkflowRunReferences(`${reserved}${real}`)).toEqual([
    { start, end: start + real.length, reference: { ...reference, runId: 'after' } },
  ]);
  expect(parseWorkflowRunReferences(`${reserved} \`${real}\``)).toEqual([]);
});

test('tag-like text in JSON metadata does not split a complete card', () => {
  const real = tag('run', { note: "example: <AixUI component='other.Card'>" });
  expect(parseWorkflowRunReferences(real)).toEqual([{ start: 0, end: real.length, reference }]);
});

test.each([
  (s: string) => `\`unmatched\n\n${s}\n\n\`later`,
  (s: string) => `\`unmatched\n# heading\n${s}\n\n\`later`,
  (s: string) => `- \`unmatched\n- ${s}\n- \`later`,
  (s: string) => `> \`unmatched\n\n${s}\n\n> \`later`,
])('backticks in different Markdown blocks cannot hide a real reference (%#)', (wrap) => {
  const source = wrap(tag());
  expect(parseWorkflowRunReferences(source).map((span) => span.reference)).toEqual([reference]);
  const blocks = projectWorkflowRunMessages([message('blocks', source)], (m) => m.blocks ?? []).get('blocks')!;
  expect(blocks.map(getProjectedWorkflowRun).filter(Boolean)).toEqual([reference]);
});

test('multiline inline code within one paragraph remains a literal example', () => {
  const example = `\`first line\n${tag('example')}\nlast line\``;
  expect(parseWorkflowRunReferences(example)).toEqual([]);
  expect(parseWorkflowRunReferences(`${example}\n\n${tag()}`).map((span) => span.reference)).toEqual([reference]);
});

test.each([
  ['LF', '\n'],
  ['CRLF', '\r\n'],
  ['CR', '\r'],
])('maps %s paragraphs to the original source and excludes Markdown examples', (_label, eol) => {
  const real = tag();
  const source = [
    '`unmatched',
    '',
    real,
    '',
    '`later',
    '',
    '`soft',
    tag('inline'),
    'break`',
    '',
    '```xml',
    tag('fenced'),
    '```',
    '',
    `    ${tag('indented')}`,
    '',
    `\\${tag('escaped')}`,
  ].join(eol);
  const start = source.indexOf(real);
  expect(parseWorkflowRunReferences(source)).toEqual([{ start, end: start + real.length, reference }]);
});

test('table inline tokens without line maps still protect code and do not pair across cells', () => {
  const example = `| example | other |\n|---|---|\n| \`${tag('example')}\` | text |`;
  expect(parseWorkflowRunReferences(example)).toEqual([]);
  const independent = `| \`unmatched | ${tag()} | \`later |\n|---|---|---|`;
  expect(parseWorkflowRunReferences(independent).map((span) => span.reference)).toEqual([reference]);
});

test.each([2, 3])('uses the original table cell offsets with %i backslashes before a pipe', (count) => {
  const real = tag();
  const row = (slashes: number) => `| \`left${'\\'.repeat(slashes)}|${tag('example')}\`${real} | end |`;
  // markdown-it removes one backslash, so the first cell's normalized text occurs verbatim in the next row.
  const source = ['| cards | label |', '|---|---|', row(count), row(count - 1)].join('\r\n');
  const first = source.indexOf(real);
  const second = source.lastIndexOf(real);
  expect(parseWorkflowRunReferences(source)).toEqual([
    { start: first, end: first + real.length, reference },
    { start: second, end: second + real.length, reference },
  ]);
});

test('backticks in the last and first cells of successive rows do not hide a real run', () => {
  const real = tag();
  const prefix = 'first | last\n--- | ---\nleft | `open\n';
  const source = `${prefix}${real}\` | right`;
  expect(parseWorkflowRunReferences(source)).toEqual([
    { start: prefix.length, end: prefix.length + real.length, reference },
  ]);
});

test('projects only assistant text, preserves other blocks and original SDK messages, deduplicates across history', () => {
  const tool = { type: 'tool_execution', input: tag(), output: tag(), toolName: 'start' } as Block;
  const file = { type: 'file-card', file_name: 'report.md', resource_id: 'file' } as Block;
  const legacy = { type: 'text', content: '<AixUI component="legacy.NodeResult">{}</AixUI>' };
  const messages = [
    message('u', tag(), 'user'),
    message('a', `before\n${tag()}\nafter`, 'assistant', [tool, file, legacy]),
    message('b', `same body\n${tag()}\nretained\n${tag('other')}`),
  ];
  const original = JSON.stringify(messages);
  const projection = projectWorkflowRunMessages(messages, (m) => m.blocks ?? []);
  expect(projection.get('u')!.some((b) => b.type === 'workflow-run-card')).toBe(false);
  expect((projection.get('u')![0] as TextBlock).content).toContain('&lt;AixUI');
  expect(projection.get('a')!.slice(-3)).toEqual([tool, file, legacy]);
  const cards = [...projection.values()].flat().filter((b) => b.type === 'workflow-run-card');
  expect(cards.map((b) => (b as WorkflowRunCardBlock).reference)).toEqual([
    reference,
    { ...reference, runId: 'other' },
  ]);
  expect(
    projection
      .get('b')!
      .filter((b) => b.type === 'text')
      .map((b) => (b as TextBlock).content)
      .join(''),
  ).toBe('same body\n\nretained\n');
  expect(JSON.stringify(messages)).toBe(original);
});

test('minimal SDK Blocks and non-string text content stay opaque and retain their identities', () => {
  const blocks: (Block & { content?: unknown })[] = [
    { type: 'text' },
    { type: 'text', content: undefined },
    { type: 'text', content: null },
    { type: 'text', content: 42 },
    { type: 'text', content: { example: tag() } },
    { type: 'thinking', content: tag() },
    { type: 'tool_execution', content: tag() },
  ];
  const projection = projectWorkflowRunMessages([message('minimal', '')], () => blocks).get('minimal')!;
  expect(projection).toEqual(blocks);
  projection.forEach((block, index) => {
    expect(block).toBe(blocks[index]);
    expect(getProjectedWorkflowRun(block)).toBeNull();
  });
});

test('text rewrites preserve extra SDK fields without mutating the source block', () => {
  const metadata = { source: 'assistant-stream' };
  const text = { type: 'text', content: `before${tag()}after`, metadata, complete: true };
  const projection = projectWorkflowRunMessages([message('fields', '')], () => [text]).get('fields')!;
  expect(projection[0]).toEqual({ ...text, content: 'beforeafter' });
  expect(projection[0]).not.toBe(text);
  expect(projection[0]).toHaveProperty('metadata', metadata);
  expect(text.content).toBe(`before${tag()}after`);
  expect(getProjectedWorkflowRun(projection[1])).toEqual(reference);
});

test('only a marked, correctly typed card with a valid reference is a projected run', () => {
  const [card] = projectWorkflowRunMessages([message('card', tag())], (m) => m.blocks ?? []).get('card')!;
  expect(getProjectedWorkflowRun(card)).toEqual(reference);
  const invalid: (Block & { reference?: unknown })[] = [
    { type: 'workflow-run-card' },
    { type: 'workflow-run-card', reference },
    { ...card, type: 'text' },
    { ...card, reference: undefined },
    { ...card, reference: null },
    { ...card, reference: [] },
    { ...card, reference: { workflowId: 1, runId: 'run' } },
    { ...card, reference: { workflowId: 'wf', runId: ' ' } },
  ];
  invalid.forEach((block) => expect(getProjectedWorkflowRun(block)).toBeNull());
});

test('node summary counts latest attempts once, retaining unknown aggregates', () => {
  const run = mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', status: 'running', node_count: 3 });
  const node = (node_id: string, attempt: number, status: string) =>
    mapOverviewNode({ flow_id: 'run', node_id, attempt, status });
  const summary = summarizeWorkflowRun({
    run,
    nodes: [node('n', 1, 'failed'), node('n', 2, 'succeeded'), node('m', 1, 'running')],
  });
  expect(summary.nodes.map((n) => n.status)).toEqual(['succeeded', 'running']);
  expect(summary).toMatchObject({ succeeded: 1, failed: 0, total: 3 });
  expect(
    summarizeWorkflowRun({
      run,
      nodes: [node('n', 1, 'failed'), node('n', 2, 'succeeded'), node('m', 1, 'running'), node('o', 1, 'waiting')],
    }),
  ).toMatchObject({ succeeded: 1, failed: 0, total: 3 });
  expect(summarizeWorkflowRun({ run: { ...run, nodeCount: null }, nodes: [] })).toMatchObject({
    succeeded: null,
    failed: null,
    total: null,
  });
});

test('JSON escapes round-trip IDs and attempt ties use the same first-wins rule as formal detail', () => {
  const wire =
    '<AixUI component="workflow.WorkflowRunCard">{"schemaVersion":1,"kind":"workflow-run","workflowId":"w\\u003c/aixui\\u003e","flowId":"r\\u0022"}</AixUI>';
  expect(parseWorkflowRunReferences(wire)[0].reference).toEqual({ workflowId: 'w</aixui>', runId: 'r"' });
  const run = mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', status: 'running' });
  const nodes = [
    mapOverviewNode({ flow_id: 'run', node_id: 'n', attempt: 2, status: 'succeeded' }),
    mapOverviewNode({ flow_id: 'run', node_id: 'n', attempt: 2, status: 'failed' }),
    mapOverviewNode({ flow_id: 'run', node_id: 'n', attempt: 1, status: 'running' }),
  ];
  expect(summarizeWorkflowRun({ run, nodes })).toMatchObject({ succeeded: 1, failed: 0, total: null });
});
