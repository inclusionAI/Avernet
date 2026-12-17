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
