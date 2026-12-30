export type CompressionStep = {
  stepId?: string;
  technique?: string;
  inputTokens?: number;
  outputTokens?: number;
  durationMs?: number;
  triggeredRules?: string[];
};

export const MAX_COMPRESSION_STEPS = 64;
export const MAX_COMPRESSION_STEP_RULES = 20;
export const MAX_COMPRESSION_STEP_STRING_LENGTH = 128;

function boundedText(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed.length > 0
    && trimmed.length <= MAX_COMPRESSION_STEP_STRING_LENGTH
    && !/[\u0000-\u001f\u007f]/u.test(trimmed)
    ? trimmed
    : undefined;
}

function boundedNumber(value: unknown): number | undefined {
  const parsed = typeof value === "number"
    ? value
    : typeof value === "string" && value.trim() !== ""
      ? Number(value)
      : NaN;
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= Number.MAX_SAFE_INTEGER
    ? parsed
    : undefined;
}

function boundedStringList(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const values = value
    .slice(0, MAX_COMPRESSION_STEP_RULES)
    .map(boundedText)
    .filter((item): item is string => item !== undefined);
  return values.length > 0 ? values : undefined;
}

function read(source: Record<string, unknown>, ...keys: string[]): unknown {
  for (const key of keys) {
    if (source[key] !== undefined && source[key] !== null) return source[key];
  }
  return undefined;
}

/** Copy only the bounded, public shape of structured compression steps. */
export function normalizeCompressionSteps(value: unknown): CompressionStep[] {
  if (!Array.isArray(value)) return [];
  return value
    .slice(0, MAX_COMPRESSION_STEPS)
    .flatMap((item): CompressionStep[] => {
      if (!item || typeof item !== "object" || Array.isArray(item)) return [];
      const source = item as Record<string, unknown>;
      const step: CompressionStep = {};
      const stepId = boundedText(read(source, "stepId", "step_id"));
      const technique = boundedText(read(source, "technique"));
      const inputTokens = boundedNumber(read(source, "inputTokens", "input_tokens"));
      const outputTokens = boundedNumber(read(source, "outputTokens", "output_tokens"));
      const durationMs = boundedNumber(read(source, "durationMs", "duration_ms"));
      const triggeredRules = boundedStringList(read(source, "triggeredRules", "triggered_rules"));
      if (stepId !== undefined) step.stepId = stepId;
      if (technique !== undefined) step.technique = technique;
      if (inputTokens !== undefined) step.inputTokens = inputTokens;
      if (outputTokens !== undefined) step.outputTokens = outputTokens;
      if (durationMs !== undefined) step.durationMs = durationMs;
      if (triggeredRules !== undefined) step.triggeredRules = triggeredRules;
      return Object.keys(step).length > 0 ? [step] : [];
    });
}
