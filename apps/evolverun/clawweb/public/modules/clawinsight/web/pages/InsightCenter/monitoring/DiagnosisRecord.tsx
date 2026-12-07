import { RecoveryTaskLinks } from "./session-recovery/RecoveryTaskLinks";
import { RecoveryCells } from './RecoveryCells';
import { useId, useState } from 'react';
import type { DiagnosisItem } from '../../../types/monitoring';
import { MonitoringIcon as Icon } from './MonitoringIcon';

export function getDiagnosisTitle(item: DiagnosisItem): string {
  if (item.decision === 'UNRESOLVED') return '诊断失败';
  const businessTitle = [item.businessProblemCategory, item.businessProblemSubtype]
    .map(value => value?.trim()).filter(Boolean).join(' · ');
  if (businessTitle) return businessTitle;
  if (item.decision === 'ALERT') return '异常告警';
  if (item.handlerName === 'COMPLETED') return '任务已完成';
  if (item.handlerName === 'NOT_COMPLETED') return '任务尚未完成';
  return '任务完成状态未知';
}
const timeFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
export function timeParts(value: string | null) {
  if (!value || !Number.isFinite(Date.parse(value))) return null;
  const parts = Object.fromEntries(timeFormat.formatToParts(new Date(value)).map(p => [p.type, p.value]));
  return { day: `${parts.month}-${parts.day}`, date: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}:${parts.second}` };
}
export function displayTime(value: string | null): string {
  const p = timeParts(value);
  return p ? `${p.date} ${p.time}（北京时间）` : '时间未知';
}
export function RecordTime({ value }: { value: string | null }) {
  const time = timeParts(value);
  return <span className="record-time" title={time ? `${time.date} ${time.time}（北京时间）` : '时间未知'}>{time ? <><span className="day">{time.date}</span><span>{time.time}</span></> : '时间未知'}</span>;
}
function Field({ label, value, emphasis = false }: { label: string; value: string | null; emphasis?: boolean }) {
  return <div><dt>{label}</dt><dd className={emphasis ? 'confidence' : undefined}>{value ?? '—'}</dd></div>;
}
export function DiagnosisRecord({ item, open, toggle }: { item: DiagnosisItem; open: boolean; toggle: () => void }) {
  const detailId = useId();
  const [copyMessage, setCopyMessage] = useState('');
  const title = getDiagnosisTitle(item);
  const identifier = item.traceId || item.sessionKey || item.sessionId || item.diagnosisId;
  const symbol = { ALERT: 'alert', PASS: 'check', UNRESOLVED: 'question' } as const;
  const ids = [['诊断编号', item.diagnosisId], ['Session Key', item.sessionKey], ['Session ID', item.sessionId], ['Trace ID', item.traceId]];
  const copy = async (label: string, value: string) => {
    try { await navigator.clipboard.writeText(value); setCopyMessage(`${label}已复制`); }
    catch { setCopyMessage('未能访问剪贴板，请选择并复制上方标识。'); }
  };
  return <article className={`record ${open ? 'expanded' : ''}`}>
    <button type="button" onClick={toggle} aria-expanded={open} aria-controls={detailId} className={`record-summary${open ? '' : ' diagnosis-summary'}`}>
      {!open ? <>
        <span className="record-main"><span className={`decision-symbol ${item.decision.toLowerCase()}`}><Icon name={symbol[item.decision]} /></span>
          <span className="record-text"><strong className="record-title" title={title}>{title}</strong>
            <small className="diagnosis-impact">{item.businessDiagnosis || item.systemDiagnosis || '—'}</small></span></span>
        <span className="diagnosis-session"><span className="mono" title={item.sessionId ?? undefined}>{item.sessionId || '—'}</span>
          <small title={displayTime(item.occurredAt)}>{displayTime(item.occurredAt).replace('（北京时间）', '')}</small></span>
        <RecoveryCells summary={item.recoverySummary} />
      </> : <>
      <span className="record-main">
        <span className={`decision-symbol ${item.decision.toLowerCase()}`}><Icon name={symbol[item.decision]} /></span>
        <span className="record-text"><span className="record-title-line"><span className="record-title" title={title}>{title}</span></span><span className="record-session mono" title={identifier}>{identifier}</span></span>
      </span>
      <span className="summary-tc mono" title={item.tcFaultLabel ?? '—'}>{item.tcFaultLabel ?? '—'}</span>
      <RecordTime value={item.occurredAt} /></>}
      <Icon name="chevron" className="expand-icon" />
    </button>
    {open && <div id={detailId} className="record-detail">
      <RecoveryTaskLinks eventId={item.diagnosisId} summary={item.recoverySummary} />
      <div className="diagnosis-narratives">{[['业务诊断', item.businessDiagnosis, 'text'], ['系统诊断', item.systemDiagnosis, 'code']].map(([label, text, icon]) => <section key={label} className="narrative"><h3 className="narrative-label"><Icon name={icon as 'text' | 'code'} />{label}</h3><p>{text ?? '—'}</p></section>)}</div>
      <dl className="detail-grid">
        <Field label="TC 故障标签" value={item.tcFaultLabel} /><Field label="诊断置信度" value={item.confidence === null ? null : `${(item.confidence * 100).toFixed(1)}%`} emphasis />
        <Field label="业务问题类型" value={item.businessProblemCategory} /><Field label="业务问题子类型" value={item.businessProblemSubtype} />
        <Field label="任务是否完成" value={item.decision === 'UNRESOLVED' ? '未判定' : item.handlerName === 'COMPLETED' ? '是' : item.handlerName === 'NOT_COMPLETED' ? '否' : '未知'} /><Field label="是否人工纠错" value={item.decision === 'UNRESOLVED' ? '未判定' : item.humanIntervention ? '是' : '否'} />
        <Field label="会话时间" value={displayTime(item.occurredAt)} /><Field label="诊断完成时间" value={displayTime(item.diagnosedAt)} />
      </dl>
      <div className="detail-identifiers">{ids.map(([label, value]) => value && <div className="id-line" key={label}><span>{label}</span><code>{value}</code><button className="copy-btn" type="button" aria-label={`复制${label}`} onClick={() => void copy(label!, value)}><Icon name="copy" /></button></div>)}</div>
      <p className="copy-message" role="status">{copyMessage}</p>
    </div>}
  </article>;
}
