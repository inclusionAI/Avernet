export function MonitoringEnrollment({ onOpenSettings }: { onOpenSettings?: () => void }) {
  return <section className="enrollment-panel diagnosis-enrollment" aria-label="未接入诊断">
    <h2>此 Bot 尚未开启诊断</h2>
    <p>开启后，可在这里查看异常会话、诊断结论和自愈进展。</p>
    {onOpenSettings && <button type="button" className="settings-entry" onClick={onOpenSettings}>前往诊断监控设置</button>}
  </section>;
}
