/** Shared by the hourly TC reader and the effective roster returned to collectors. */
export function supportsDiagnosis(engine: string, kind: string): boolean {
  return (engine === 'openclaw' && (kind === 'personal' || kind === 'service'))
    || (engine === 'teclaw' && kind === 'personal');
}

export function initialDiagnosisConfig(engine: string, kind: string) {
  return {
    team_key: 'default', active_engine: engine, bot_type: kind, high_protection: false,
    notifications: { owner: { enabled: true }, group: { enabled: true } },
  };
}

/** Caller validates the business configuration. Only derived fields belong to diagnosis. */
export function withDiagnosisMetadata(raw: string, engine: string, kind: string, team: { key: string; high: boolean }) {
  const obj = JSON.parse(raw);
  const inherited = obj.team_key === undefined ? team.key : undefined;
  if (obj.active_engine === engine && obj.bot_type === kind && obj.high_protection === team.high
    && obj.diagnosis_team_key === inherited) return raw;
  return JSON.stringify({ ...obj, active_engine: engine, bot_type: kind, high_protection: team.high,
    diagnosis_team_key: inherited });
}
