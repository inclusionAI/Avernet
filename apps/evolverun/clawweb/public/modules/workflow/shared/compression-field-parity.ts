export const COMPRESSION_FIELD_LAYERS = ["structured", "prompt", "finalRequest"] as const;
export const MAX_COMPRESSION_EVIDENCE_FIELDS = 32;

type Layer = typeof COMPRESSION_FIELD_LAYERS[number];

export type CompressionFieldParity = {
  field: string;
  consumer?: string;
  status: "match" | "mismatch" | "unavailable";
  missingLayers: Layer[];
};

// Exact label grammar from ClawMind's evidence-critical observer.
const LABEL = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,63}$/u;

/** Read sanitized API rows, not the journal's raw digest-bearing evidence. */
export function readCompressionFieldParity(value: unknown): CompressionFieldParity[] {
  if (!Array.isArray(value)) return [];
  const fields = new Map<string, CompressionFieldParity | null>();
  for (const entry of value.slice(0, MAX_COMPRESSION_EVIDENCE_FIELDS)) {
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) continue;
    const { field, consumer, status, missingLayers } = entry as Record<string, unknown>;
    if (typeof field !== "string" || !LABEL.test(field)) continue;
    const hasConsumer = Object.hasOwn(entry, "consumer");
    if (hasConsumer && (typeof consumer !== "string" || !LABEL.test(consumer))) continue;
    if (status !== "match" && status !== "mismatch" && status !== "unavailable") continue;
    if (!Array.isArray(missingLayers) || missingLayers.length > COMPRESSION_FIELD_LAYERS.length) continue;
    const missing = COMPRESSION_FIELD_LAYERS.filter((layer) => missingLayers.includes(layer));
    if (missing.length !== missingLayers.length || (status === "unavailable") !== (missing.length > 0)) continue;

    // The producer declares each field once. Do not pick a winner for an ambiguous field.
    fields.set(field, fields.has(field) ? null : {
      field, ...(hasConsumer && typeof consumer === "string" ? { consumer } : {}), status, missingLayers: missing,
    });
  }
  return [...fields.values()].filter((row): row is CompressionFieldParity => row !== null);
}
