/** Only an explicit current-turn filter can opt an existing TeClaw service into diagnosis. */
export function validInputFilter(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= 1024;
}

/** Shared by the hourly TC reader and the effective roster returned to collectors. */
export function supportsDiagnosis(engine: string, kind: string, filter?: unknown): boolean {
  if (filter !== undefined) return engine === 'teclaw' && (kind === 'personal' || kind === 'service') && validInputFilter(filter);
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
