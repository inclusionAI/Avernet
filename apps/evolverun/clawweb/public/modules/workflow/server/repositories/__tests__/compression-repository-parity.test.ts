import { describe, expect, it, vi } from "vitest";
import { baseMs, digestA, digestB, matchDigests, simpleLegacy, sqliteFixture } from "./compression-repository-fixture.js";

describe("CompressionRepository parity boundaries", () => {
  it("keeps parity from canonical journal stats in flow detail across projection merge and fallback", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", "Bot:Owner");
      const forged = [{ field: "wrong-source", status: "match", layerDigests: matchDigests }];
      f.evidence("run", "wf-1", "current", 1, baseMs, {
        evidence: forged,
        stats: { evidence: forged },
        structuredContext: { stats: { inputTokens: 100, outputTokens: 60, evidence: [
          { field: "Approval.id:v1-OK", consumer: "review", status: "match", layerDigests: matchDigests },
          { field: "amount", status: "mismatch", layerDigests: { ...matchDigests, finalRequest: digestB } },
          { field: "currency", status: "unavailable", layerDigests: { prompt: digestA } },
        ] } },
        session: { summary: { inputTokens: 20, evidence: forged }, phases: [{ phase: "pre-run", inputTokens: 10, evidence: forged }] },
      });
      f.observation("run", "wf-1", "current", 1, baseMs, { phase: "structured-context", input: 120, output: 65,
        metadata: { source: "structuredContext.stats", evidence: forged, evidenceFields: forged } });
      f.evidence("run", "wf-1", "legacy", 2, baseMs + 1, { stats: { ...simpleLegacy, evidence: forged } });
      f.observation("run", "wf-1", null, 3, baseMs + 2, { id: "standalone", phase: "structured-context", input: 30, output: 30,
        metadata: { source: "structuredContext.stats", evidence: forged, evidenceFields: forged } });
      const expected = [
        { field: "Approval.id:v1-OK", consumer: "review", status: "match", missingLayers: [] },
        { field: "amount", status: "mismatch", missingLayers: [] },
        { field: "currency", status: "unavailable", missingLayers: ["structured", "finalRequest"] },
      ];

      const detail = await f.repo.listByFlowId("run");
      expect(detail.events[0]).toMatchObject({ eventId: "current", inputTokens: 120, evidenceFields: expected });
      expect(detail.events[0].compression.evidenceFields).toEqual(expected);
      expect(detail.events.slice(1).every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
      for (const privateValue of ["wrong-source", "layerDigests", digestA, digestB]) {
        expect(JSON.stringify(detail)).not.toContain(privateValue);
      }
      const overview = await f.repo.listOverview();
      expect(overview.events).toHaveLength(6);
      expect(overview.events.every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
      expect(overview.summary).toMatchObject({ eventCount: 6, inputTokens: 190, outputTokens: 120, savedTokens: 70 });
      expect(JSON.stringify(overview)).not.toContain("evidenceFields");

      f.raw.exec("DROP TABLE workflow_compression_observations");
      const journalOnly = await f.repo.listByFlowId("run");
      expect(journalOnly.events[0]).toMatchObject({ inputTokens: 100, evidenceFields: expected });
      expect(journalOnly.events[0].compression.evidenceFields).toEqual(expected);
      expect(journalOnly.events.slice(1).every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
    } finally {
      await f.db.close();
    }
  });

  it("does not turn unexpected projection SQL failures into evidence-only responses", async () => {
    const f = sqliteFixture();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      f.raw.exec("ALTER TABLE workflow_compression_observations RENAME COLUMN metadata_json TO incompatible_metadata");
      await expect(f.repo.listByFlowId("run")).rejects.toThrow(/metadata_json/);
    } finally {
      warn.mockRestore();
      await f.db.close();
    }
  });

  it("does not turn unexpected projection SQL failures into evidence-only responses", async () => {
    const f = sqliteFixture();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      f.raw.exec("ALTER TABLE workflow_compression_observations RENAME COLUMN metadata_json TO incompatible_metadata");
      await expect(f.repo.listByFlowId("run")).rejects.toThrow(/metadata_json/);
    } finally {
      warn.mockRestore();
      await f.db.close();
    }
  });
});
