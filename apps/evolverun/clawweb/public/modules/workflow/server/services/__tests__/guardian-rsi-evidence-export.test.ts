import { describe, expect, it } from "vitest";
import {
  GUARDIAN_EXPERIMENT_CSV_ENCODING,
  GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
  GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
} from "../../contracts/guardian-rsi-experiment.js";
import { buildGuardianRsiEvidencePackage, renderGuardianRsiEvidenceCsv } from "../guardian-rsi-evidence-export.js";
import { buildGuardianRsiExperimentView } from "../guardian-rsi-experiment-view.js";
import type { GuardianRepairEpisode, GuardianRepairEpisodeStats } from "../../contracts/guardian-rsi.js";

function parseCsvLine(line: string): string[] {
  const cells: string[] = []
  let cell = ''
  let quoted = false
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index]
    if (char === '"') {
      if (quoted && line[index + 1] === '"') { cell += '"'; index += 1 }
      else quoted = !quoted
    } else if (char === ',' && !quoted) {
      cells.push(cell); cell = ''
    } else cell += char
  }
  cells.push(cell)
  return cells
}

const stats: GuardianRepairEpisodeStats = {
  total: 2, received: 2, applied: 2, succeeded: 1, failed: 1, rescued: 1, notApplied: 0,
  analysisDegraded: 0, proposed: 0, settled: 2, unverified: 0, appliedRate: 1, successRate: 0.5,
  rescueRate: 0.5, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 0,
  failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 0, lessonPrecisionDenominator: 0,
  lessonPrecision: 0, timeToRecoveryMsNumerator: 0, timeToRecoveryMsDenominator: 0,
  timeToRecoveryMs: 0, fallbackNumerator: 0, fallbackDenominator: 2, fallbackRate: 0,
  costPerRescueMsNumerator: 10, costPerRescueMsDenominator: 1, costPerRescueMs: 10,
  byAction: [], byResolution: [],
};

function episode(
  id: string,
  resolution: "rescued" | "failed",
  arm: "baseline" | "candidate",
  metadata: Record<string, unknown> = {},
): GuardianRepairEpisode {
  return {
    episodeId: id, phase: "settled", resolution, flowId: "flow-1", workflowId: "wf-1", runId: "run-1",
    nodeId: "node-1", executorType: "http", attempt: 1, maxAttempts: 1, failureSignature: "timeout:v1",
    observedFailureMode: "timeout", proposedFailureReason: null, action: "retry", lessonIdHit: null,
    analysisStatus: "succeeded", applied: true, succeeded: resolution === "rescued", analysisLatencyMs: 10,
    createdAt: id === "base" ? 10 : 20, source: "clawmind-guardian", scope: "attempt",
    evidence: {
      experimentArm: arm,
      artifactRefs: ["sha256:artifact-a"],
      traceRefs: [`trace:${id}`],
      ...metadata,
    } as never,
  };
}

function isFormulaLike(value: string): boolean {
  return /^(?:[\t\r\n]|[\s\p{Cc}\p{Cf}]*[=+@\-＝＋＠－])/u.test(value);
}

function decodeSpreadsheetSafeCell(cell: string, encoding: string): string {
  if (encoding !== GUARDIAN_EXPERIMENT_CSV_ENCODING) throw new Error(`unsupported CSV encoding: ${encoding}`);
  if (cell.startsWith("''")) return cell.slice(1);
  if (cell.startsWith("'") && isFormulaLike(cell.slice(1))) return cell.slice(1);
  return cell;
}

function canonicalCsvValue(cell: string, expected: unknown, encoding: string): unknown {
  if (expected == null) return cell === "" ? null : cell;
  const decoded = decodeSpreadsheetSafeCell(cell, encoding);
  return typeof expected === "string" ? decoded : JSON.parse(decoded);
}

describe("Guardian RSI evidence package export", () => {
  it("keeps only allowlisted episode evidence and records absent config instead of inventing it", () => {
    const episodes = [
      episode("base", "failed", "baseline", {
        experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "baseline:r3", botId: "bot-1",
      }),
      episode("candidate", "rescued", "candidate", {
        experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "candidate:r7",
      }),
    ];
    const view = buildGuardianRsiExperimentView({
      stats, episodes, workflowId: "wf-1", generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });
    const pkg = buildGuardianRsiEvidencePackage({ view, episodes, detailPath: item => `/detail/${item.episodeId}` });

    expect(pkg.contractVersion).toBe("guardian-rsi-evidence-package/v1");
    expect(pkg.experimentConfig).toMatchObject({
      recorded: true,
      source: "episode-evidence",
      confidenceLevel: 0.95,
      experimentId: "exp-2026-12-31",
      pairingStrategy: GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
      pairKeySchema: GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
      csvEncoding: GUARDIAN_EXPERIMENT_CSV_ENCODING,
    });
    expect(pkg.experiment.pairedComparison).toMatchObject({
      pairingStrategy: GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
      pairKeySchema: GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
    });
    expect(pkg.artifactManifest.artifacts).toEqual([{ ref: "sha256:artifact-a", kind: "artifact-ref" }]);
    expect(pkg.episodes[0]).toMatchObject({ episodeId: "base", arm: "baseline", traceRefs: ["trace:base"] });
    expect(pkg.episodes[0]).toMatchObject({ experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r3", botId: "bot-1", failureSignature: "timeout:v1" });
    expect(pkg.episodes[0]?.pairKey).toContain("wf-1");
    expect(pkg.episodes[0]).not.toHaveProperty("proposedFailureReason");
    expect(pkg.experiment.pairedComparison).toMatchObject({ comparablePairCount: 1, effect: 1 });
  });

  it("renders a deterministic CSV without prompt or reasoning fields", () => {
    const episodes = [
      episode("base", "failed", "baseline", { experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r3" }),
      episode("candidate", "rescued", "candidate", { experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "candidate:r7" }),
    ];
    const view = buildGuardianRsiExperimentView({
      stats, episodes, workflowId: "wf-1", generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });
    const csv = renderGuardianRsiEvidenceCsv(buildGuardianRsiEvidencePackage({ view, episodes, detailPath: item => `/detail/${item.episodeId}` }));

    expect(csv.split("\n")[0]).toBe("rowType,arm,experimentId,manifestDigest,mechanismRevisionId,botId,episodeId,workflowId,flowId,runId,nodeId,failureSignature,episodePairKey,createdAt,phase,resolution,applied,succeeded,metricValue,metricNumerator,metricDenominator,ciLower,ciUpper,ciMethod,pairKey,pairCount,comparablePairCount,candidateWins,baselineWins,ties,effect,artifactRefs,traceRefs,detailPath,pairingStrategy,pairKeySchemaId,csvEncoding");
    expect(csv).toContain("episode,baseline,exp-2026-12-31,sha256:");
    expect(csv).toContain("episode,candidate,exp-2026-12-31,sha256:");
    expect(csv).toContain("cohort:baseline,baseline");
    expect(csv).toContain("cohort:candidate,candidate");
    expect(csv).toContain("cohort:holdout,holdout");
    expect(csv).toContain("workflow-flow-run-node-failure-signature,1,1,1,0,0,1");
    expect(csv).not.toMatch(/prompt|reasoning/i);
    const rows = csv.trim().split("\n").map(parseCsvLine);
    expect(new Set(rows.map(row => row.length))).toEqual(new Set([37]));
    const paired = rows.find(row => row[0] === "paired-comparison");
    expect(paired?.[24]).toBe("workflow-flow-run-node-failure-signature");
    expect(paired?.[31]).toBe("");
    expect(paired?.[32]).toBe("");
    expect(paired?.[33]).toBe("");
    expect(paired?.[34]).toBe(GUARDIAN_EXPERIMENT_PAIRING_STRATEGY);
    expect(paired?.[35]).toBe(GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA.id);
    expect(paired?.[36]).toBe(GUARDIAN_EXPERIMENT_CSV_ENCODING);
    const episodeRow = rows.find(row => row[0] === "episode" && row[1] === "baseline");
    expect(episodeRow?.[2]).toBe("exp-2026-12-31");
    expect(episodeRow?.[3]).toBe(`sha256:${"a".repeat(64)}`);
    expect(episodeRow?.[4]).toBe("baseline:r3");
    expect(episodeRow?.[5]).toBe("");
    expect(episodeRow?.[11]).toBe("timeout:v1");
    expect(episodeRow?.[12]).toContain("wf-1");
    const overall = rows.find(row => row[0] === "overall");
    expect(overall?.[18]).toBe("0.5");
    expect(overall?.[19]).toBe("1");
    expect(overall?.[20]).toBe("2");

    const formulaEpisode = { ...episode("formula", "failed", "baseline"), flowId: "=HYPERLINK(\"https://example.test\",\"x\")" };
    const formulaCsv = renderGuardianRsiEvidenceCsv(buildGuardianRsiEvidencePackage({
      view,
      episodes: [formulaEpisode],
      detailPath: item => `/detail/${item.episodeId}`,
    }));
    expect(formulaCsv).toContain("'=HYPERLINK(\"\"https://example.test\"\",\"\"x\"\")");
    const formulaRows = formulaCsv.trim().split("\n").map(parseCsvLine);
    const formulaHeader = formulaRows[0]!;
    const formulaRow = formulaRows.find(row => row[0] === "episode")!;
    expect(decodeSpreadsheetSafeCell(
      formulaRow[formulaHeader.indexOf("flowId")]!,
      formulaRow[formulaHeader.indexOf("csvEncoding")]!,
    )).toBe(formulaEpisode.flowId);

    const apostropheEpisode = { ...episode("apostrophe", "failed", "baseline"), flowId: "'=literal" };
    const apostropheCsv = renderGuardianRsiEvidenceCsv(buildGuardianRsiEvidencePackage({
      view,
      episodes: [apostropheEpisode],
      detailPath: item => `/detail/${item.episodeId}`,
    }));
    const apostropheRows = apostropheCsv.trim().split("\n").map(parseCsvLine);
    const apostropheHeader = apostropheRows[0]!;
    const apostropheRow = apostropheRows.find(row => row[0] === "episode")!;
    expect(apostropheRow[apostropheHeader.indexOf("flowId")]).toBe("''=literal");
    expect(decodeSpreadsheetSafeCell(
      apostropheRow[apostropheHeader.indexOf("flowId")]!,
      apostropheRow[apostropheHeader.indexOf("csvEncoding")]!,
    )).toBe(apostropheEpisode.flowId);

    const packageWithLegacyBotId = buildGuardianRsiEvidencePackage({
      view,
      episodes: [episode("legacy-bot", "rescued", "candidate", { bot_id: "bot-legacy" })],
      detailPath: item => `/detail/${item.episodeId}`,
    });
    expect(packageWithLegacyBotId.episodes[0]?.botId).toBe("bot-legacy");
  });

  it.each([false, true])("exports all conflicting observations but only undisputed results (other valid pair: %s)", withValidPair => {
    const binding = { experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, pairKey: "disputed" };
    const episodes = [
      episode("base", "failed", "baseline", { ...binding, mechanismRevisionId: "b1" }),
      episode("c1", "rescued", "candidate", { ...binding, mechanismRevisionId: "c1" }),
      episode("c2", "failed", "candidate", { ...binding, mechanismRevisionId: "c2" }),
    ];
    if (withValidPair) episodes.push(
      episode("good-b", "rescued", "baseline", { ...binding, pairKey: "good", mechanismRevisionId: "b1" }),
      episode("good-c", "failed", "candidate", { ...binding, pairKey: "good", mechanismRevisionId: "c2" }),
    );
    const detailPath = (item: GuardianRepairEpisode) => `/detail/${item.episodeId}`;
    const view = buildGuardianRsiExperimentView({ stats, episodes, workflowId: "wf-1", detailPath });
    const pkg = buildGuardianRsiEvidencePackage({ view, episodes, detailPath });
    const count = withValidPair ? 1 : 0;
    expect(pkg.experiment.pairedComparison).toMatchObject({ pairCount: count, comparablePairCount: count, candidateWins: 0, baselineWins: count, ties: 0, effect: withValidPair ? -1 : null, confidenceInterval: null });
    const observations = episodes.map(item => [item.episodeId, item.evidence?.mechanismRevisionId]);
    expect(pkg.episodes.map(item => [item.episodeId, item.mechanismRevisionId])).toEqual(observations);
    const [header, ...rows] = renderGuardianRsiEvidenceCsv(pkg).trim().split("\n").map(parseCsvLine);
    const column = (row: string[], name: string) => row[header!.indexOf(name)];
    expect(rows.filter(row => row[0] === "episode").map(row => [column(row, "episodeId"), column(row, "mechanismRevisionId")])).toEqual(observations);
    const paired = rows.find(row => row[0] === "paired-comparison")!;
    expect(["pairCount", "comparablePairCount", "candidateWins", "baselineWins", "ties", "effect", "ciLower", "ciUpper", "ciMethod"].map(name => column(paired, name)))
      .toEqual([String(count), String(count), "0", String(count), "0", withValidPair ? "-1" : "", "", "", ""]);
  });

  it("publishes the v1 wire recipe and fixed keys for independent consumers", () => {
    const episodes = [
      { ...episode("legacy", "failed", "baseline"), workflowId: "wf|1", flowId: "flow/1", runId: null, failureSignature: "50%" },
      episode("explicit", "rescued", "candidate", { pairKey: "  left|right%  " }),
      episode("partial", "failed", "baseline", { mechanismRevisionId: "r1", pairKey: "p" }),
      episode("bound", "rescued", "candidate", {
        experimentId: "exp:1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "r2",
      }),
    ];
    const detailPath = (item: GuardianRepairEpisode) => `/detail/${item.episodeId}`;
    const view = buildGuardianRsiExperimentView({ stats, episodes, workflowId: null, detailPath });
    const pkg = buildGuardianRsiEvidencePackage({ view, episodes, detailPath });
    expect(pkg.experimentConfig.pairKeySchema).toMatchObject({
      id: "guardian-rsi-scoped-pair-key/v1",
      defaultComponents: ["flowId", "runId", "nodeId", "failureSignature"], defaultComponentSeparator: "\u001f",
      missingComponentValue: "", scopeComponents: {
        assigned: ["workflowId", "assigned", "experimentId", "manifestDigest"], legacy: ["workflowId", "legacy"],
      },
      encoding: "encodeURIComponent-per-outer-component", outerSeparator: "|",
      assignedPairRequires: ["experimentId", "manifestDigest", "mechanismRevisionId"],
    });
    const expected = [
      "wf%7C1|legacy|flow%2F1%1F%1Fnode-1%1F50%25", "wf-1|legacy|left%7Cright%25", "wf-1|assigned|||p",
      "wf-1|assigned|exp%3A1|sha256%3Aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|flow-1%1Frun-1%1Fnode-1%1Ftimeout%3Av1",
    ];
    // Independent consumer of the exported recipe and original observations. The
    // oracle is literal wire bytes, not another call into the projection service.
    const schema = pkg.experimentConfig.pairKeySchema;
    const recomputed = episodes.map(item => {
      const evidence = item.evidence ?? {};
      const kind = schema.assignedWhenAnyPresent.some(field => Object.hasOwn(evidence, field)) ? "assigned" : "legacy";
      const outerFields = { workflowId: item.workflowId, assigned: "assigned", legacy: "legacy",
        experimentId: evidence.experimentId, manifestDigest: evidence.manifestDigest };
      const value = evidence.pairKey?.trim().slice(0, 512)
        || schema.defaultComponents.map(field => item[field] ?? schema.missingComponentValue).join(schema.defaultComponentSeparator);
      return [...schema.scopeComponents[kind].map(field => outerFields[field] ?? schema.missingComponentValue), value]
        .map(encodeURIComponent).join(schema.outerSeparator);
    });
    expect(recomputed).toEqual(expected);
    expect(pkg.episodes.map(item => item.pairKey)).toEqual(expected);
    const [header, ...rows] = renderGuardianRsiEvidenceCsv(pkg).trim().split("\n").map(parseCsvLine);
    expect(rows.filter(row => row[0] === "episode").map(row => row[header!.indexOf("episodePairKey")])).toEqual(expected);
  });

  it("exports scoped default and explicit pair keys and keeps every JSON episode column aligned with CSV", () => {
    const digestA = `sha256:${"a".repeat(64)}`;
    const digestB = `sha256:${"b".repeat(64)}`;
    const episodes: GuardianRepairEpisode[] = [
      episode("default-base", "failed", "baseline", { mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA }),
      episode("default-candidate", "rescued", "candidate", { mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA }),
      episode("explicit-base", "failed", "baseline", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "explicit-pair", botId: "bot-base",
      }),
      episode("explicit-candidate", "rescued", "candidate", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "explicit-pair", botId: "bot-candidate",
      }),
      episode("workflow-base", "failed", "baseline", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "workflow-isolation",
      }),
      { ...episode("workflow-candidate", "rescued", "candidate", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "workflow-isolation",
      }), workflowId: "wf-2" },
      episode("experiment-base", "failed", "baseline", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "experiment-isolation",
      }),
      episode("experiment-candidate", "rescued", "candidate", {
        mechanismRevisionId: "r1", experimentId: "exp-2", manifestDigest: digestA, pairKey: "experiment-isolation",
      }),
      episode("manifest-base", "failed", "baseline", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestA, pairKey: "manifest-isolation",
      }),
      episode("manifest-candidate", "rescued", "candidate", {
        mechanismRevisionId: "r1", experimentId: "exp-1", manifestDigest: digestB, pairKey: "manifest-isolation",
      }),
    ];
    const view = buildGuardianRsiExperimentView({
      stats, episodes, workflowId: "wf-1", generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });
    const pkg = buildGuardianRsiEvidencePackage({
      view, episodes, detailPath: item => `/detail/${item.episodeId}`,
    });
    const csv = renderGuardianRsiEvidenceCsv(pkg);
    const header = parseCsvLine(csv.split("\n")[0]!);
    const rows = csv.trim().split("\n").map(parseCsvLine);
    const episodeRows = rows.filter(row => row[header.indexOf("rowType")] === "episode");
    const rowByEpisodeId = new Map(episodeRows.map(row => [row[header.indexOf("episodeId")], row]));

    expect(pkg.experiment.pairedComparison).toMatchObject({
      pairCount: 2,
      comparablePairCount: 2,
      candidateWins: 2,
      baselineWins: 0,
      ties: 0,
      effect: 1,
    });
    const assignedPrefix = "wf-1|assigned|exp-1|sha256%3Aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|";
    expect(pkg.episodes.slice(0, 4).map(item => item.pairKey)).toEqual([
      assignedPrefix + "flow-1%1Frun-1%1Fnode-1%1Ftimeout%3Av1",
      assignedPrefix + "flow-1%1Frun-1%1Fnode-1%1Ftimeout%3Av1",
      assignedPrefix + "explicit-pair",
      assignedPrefix + "explicit-pair",
    ]);
    expect(pkg.episodes.find(item => item.episodeId === "workflow-base")?.pairKey)
      .not.toBe(pkg.episodes.find(item => item.episodeId === "workflow-candidate")?.pairKey);
    expect(pkg.episodes.find(item => item.episodeId === "experiment-base")?.pairKey)
      .not.toBe(pkg.episodes.find(item => item.episodeId === "experiment-candidate")?.pairKey);
    expect(pkg.episodes.find(item => item.episodeId === "manifest-base")?.pairKey)
      .not.toBe(pkg.episodes.find(item => item.episodeId === "manifest-candidate")?.pairKey);

    expect(header).toContain("failureSignature");
    expect(header).toContain("episodePairKey");
    expect(header).toContain("csvEncoding");
    expect(episodeRows).toHaveLength(pkg.episodes.length);
    for (const item of pkg.episodes) {
      const expected: Record<string, unknown> = {
        rowType: "episode",
        arm: item.arm,
        experimentId: item.experimentId,
        manifestDigest: item.manifestDigest,
        mechanismRevisionId: item.mechanismRevisionId,
        botId: item.botId,
        episodeId: item.episodeId,
        workflowId: item.workflowId,
        flowId: item.flowId,
        runId: item.runId,
        nodeId: item.nodeId,
        failureSignature: item.failureSignature,
        episodePairKey: item.pairKey,
        createdAt: item.createdAt,
        phase: item.phase,
        resolution: item.resolution,
        applied: item.applied,
        succeeded: item.succeeded,
        metricValue: null,
        metricNumerator: null,
        metricDenominator: null,
        ciLower: null,
        ciUpper: null,
        ciMethod: null,
        pairKey: null,
        pairCount: null,
        comparablePairCount: null,
        candidateWins: null,
        baselineWins: null,
        ties: null,
        effect: null,
        artifactRefs: item.artifactRefs,
        traceRefs: item.traceRefs,
        detailPath: item.detailPath,
        pairingStrategy: GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
        pairKeySchemaId: GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA.id,
        csvEncoding: GUARDIAN_EXPERIMENT_CSV_ENCODING,
      };
      const row = rowByEpisodeId.get(item.episodeId)!;
      const encoding = row[header.indexOf("csvEncoding")]!;
      expect(row.map((cell, index) => canonicalCsvValue(cell!, expected[header[index]!], encoding)))
        .toEqual(header.map(column => expected[column]));
    }
  });
});
