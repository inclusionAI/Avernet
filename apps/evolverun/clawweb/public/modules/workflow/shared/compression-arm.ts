/** Producer-reported configuration label, not an observed compression outcome. */
export type CompressionArm = "baseline" | "experiment";

export function readCompressionArm(value: unknown): CompressionArm | undefined {
  return value === "baseline" || value === "experiment" ? value : undefined;
}
