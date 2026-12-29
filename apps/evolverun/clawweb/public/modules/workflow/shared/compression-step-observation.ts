export type CompressionStepObservation = {
  stepId?: string;
  technique?: string;
  inputTokens?: number;
  outputTokens?: number;
  durationMs?: number;
  triggeredRules?: string[];
};

const MAX_STEPS = 64; // ClawMind's v1 producer limit.
const MAX_TOKENS = 1_000_000_000;
const MAX_DURATION_MS = 86_400_000;
const STEP_ID = /^(?:configured-step-[1-9][0-9]*|step-[1-9][0-9]*|overflow|llm-summarize)$/u;
const TECHNIQUES = new Set([
  "verbatim", "dedup", "fuzzy-dedup", "error-purge", "truncate", "priority-evict",
  "key-value-extract", "sentence-score", "llm-summarize", "unknown",
]);
const RULES = new Set(["configured", "token-count-reduced", "budget-overflow", "llm-configured"]);

function boundedInteger(value: unknown, max: number): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= max;
}

/** Project only ClawMind v1 step metadata. Never copy arbitrary nested content. */
export function readCompressionSteps(value: unknown): CompressionStepObservation[] {
  if (!Array.isArray(value)) return [];
  return value.slice(0, MAX_STEPS).flatMap((entry: unknown) => {
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) return [];
    const { stepId, technique, inputTokens, outputTokens, durationMs, triggeredRules } = entry as Record<string, unknown>;
    const step: CompressionStepObservation = {};
    if (typeof stepId === "string" && stepId.length <= 64 && STEP_ID.test(stepId)) step.stepId = stepId;
    if (typeof technique === "string" && TECHNIQUES.has(technique)) step.technique = technique;
    if (boundedInteger(inputTokens, MAX_TOKENS)) step.inputTokens = inputTokens;
    if (boundedInteger(outputTokens, MAX_TOKENS)) step.outputTokens = outputTokens;
    if (boundedInteger(durationMs, MAX_DURATION_MS)) step.durationMs = durationMs;
    if (Array.isArray(triggeredRules)) {
      const rules = [...new Set(triggeredRules.slice(0, 50)
        .filter((rule): rule is string => typeof rule === "string" && RULES.has(rule)))];
      if (rules.length) step.triggeredRules = rules;
    }
    return Object.keys(step).length ? [step] : [];
  });
}
