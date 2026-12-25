import { CompressionError, type CompressionCommands, type CompressionInput, type CompressionQueue,
  type CompressionRunner } from '../contracts/compression-job.js';

const algorithms = ['full', 'recency', 'priority', 'summary', 'random', 'typed', 'typed-compact'];
const fields = ['name', 'cases', 'seed', 'budgetPercent', 'algorithms'];

function invalid(): never {
  throw new CompressionError('invalid', '实验配置无效，请检查名称、样本数、随机种子、预算和对比算法。');
}
function validate(value: unknown, keys: string[]): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== keys.length
    || !keys.every(key => Object.hasOwn(value, key))) invalid();
  return value as Record<string, unknown>;
}
function integer(value: unknown, min: number, max: number): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < min || value > max) invalid();
  return value;
}
export function parseCompressionInput(value: unknown): CompressionInput {
  const input = validate(value, fields);
  const { name, algorithms: chosen } = input;
  if (typeof name !== 'string' || !name.trim() || name.trim().length > 80 || name.trim().startsWith('--')
    || /[\x00-\x1f\x7f]/.test(name)) invalid();
  if (!Array.isArray(chosen) || chosen.length < 2 || chosen.length > algorithms.length || !chosen.includes('full')
    || chosen.some(item => !algorithms.includes(item)) || new Set(chosen).size !== chosen.length) invalid();
  return {
    name: name.trim(), cases: integer(input.cases, 4, 200), seed: integer(input.seed, 1, 2147483647),
    budgetPercent: integer(input.budgetPercent, 1, 100), algorithms: algorithms.filter(id => chosen.includes(id)),
  };
}

export function compressionCommands(queue: CompressionQueue): CompressionCommands {
  return {
    executor: () => queue.executor(),
    submit(owner, body) {
      const { requestId, ...params } = validate(body, [...fields, 'requestId']);
      if (typeof requestId !== 'string' || !/^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i.test(requestId)) invalid();
      const runId = `tc-${requestId.toLowerCase()}`;
      return queue.enqueue(owner, { runId, input: parseCompressionInput(params) });
    },
  };
}

/** The independent worker only consumes jobs it holds. No simulated percent or partial results. */
export async function processNextCompression(queue: CompressionQueue, worker: string, runner: CompressionRunner) {
  const task = await queue.claim(worker);
  if (!task) return 'idle';
  const { runId, config } = task;
  try {
    const input = parseCompressionInput(JSON.parse(config));
    const results = await runner.run({ runId, input });
    if (results.cases.length !== input.cases * input.algorithms.length || !results.metrics.length) {
      throw new Error('Incomplete experiment');
    }
    await queue.settle(worker, runId, results);
    return 'completed';
  } catch {
    // The previous transaction has rolled back. Do not persist stderr, environment or filesystem paths.
    await queue.settle(worker, runId, null);
    return 'failed';
  }
}
