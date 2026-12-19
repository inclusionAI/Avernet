import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import MonitoringPanel from '../MonitoringPanel';
import { beijingDateRange } from '../MonitoringControls';
import type { BotOption, DiagnosisItem, DiagnosisPage } from '../../../../types/monitoring';
import { sessionRecoveryApi } from '../../../../api/session-recovery';
vi.mock('../../../../api/session-recovery', () => ({ sessionRecoveryApi: { list: vi.fn(), detail: vi.fn() } }));

const api = vi.hoisted(() => ({ options: vi.fn(), targetStatus: vi.fn(), targetDiagnoses: vi.fn(), enroll: vi.fn() }));
vi.mock('../../../../api/monitoring', async importOriginal => ({ ...await importOriginal<object>(), monitoringApi: api }));
const option = (botId: string): BotOption => ({ botRef: botId, botId, botName: botId, ownerId: '001', env: 'test',
  enrollmentState: 'ENROLLED', capabilities: { canView: true, canRequestEnrollment: false },
  monitoring: { status: 'HEALTHY', checkedAt: '2026-09-09T09:00:00Z', lastSuccessfulCheckAt: '2026-09-09T09:00:00Z',
    diagnosisCount: 30, alertCount: 10, diagnosedSessionCount: 20, unidentifiedSessionDiagnosisCount: 0 } });
const item: DiagnosisItem = {
  diagnosisId: 'diag-1', botId: 'bot-te', decision: 'ALERT', occurredAt: '2026-09-09T09:00:00Z', diagnosedAt: '2026-09-09T09:01:00Z',
  sessionKey: null, sessionId: 'session-1', traceId: 'trace-1', tcFaultLabel: 'TC.MCP.DATA', confidence: .86,
  businessProblemCategory: '外部服务异常', businessProblemSubtype: '数据获取失败',
  systemDiagnosis: '<script>alert(1)</script>', businessDiagnosis: '未获取到结果', handlerName: null, humanIntervention: true,
};
const page = (botId = 'bot-te'): DiagnosisPage => ({ botId, page: 1, pageSize: 20, total: 30, totalPages: 2,
  problemTypes: [{ category: '外部服务异常', subtypes: ['数据获取失败', '请求超时'] }, { category: '任务执行异常', subtypes: ['执行路径缺失'] }],
  counts: { all: 30, alert: 10, pass: 10, unresolved: 10 }, items: [{ ...item, botId }] });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r; }); return { promise, resolve }; }
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(sessionRecoveryApi.list).mockResolvedValue({ items: [] });
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  api.options.mockResolvedValue({ items: [option('bot-te'), option('bot-oc')], nextCursor: null });
  api.targetStatus.mockImplementation(async botId => option(botId));
  api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page, pageSize: query.pageSize }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('MonitoringPanel', () => {
  it('shows the approved heading and three filters while retaining PASS records in ALL', async () => {
    const items = Array.from({ length: 11 }, (_, i) => ({ ...item, diagnosisId: `diag-${i}`, traceId: `trace-${i}`,
      decision: (i < 3 ? 'ALERT' : i < 10 ? 'PASS' : 'UNRESOLVED') as DiagnosisItem['decision'] }));
    api.targetDiagnoses.mockImplementation(async (_, query) => ({ ...page(), total: query.decision === 'ALL' ? 11 : 3, totalPages: 1,
      counts: { all: 11, alert: 3, pass: 7, unresolved: 1 }, items: items.filter(i => query.decision === 'ALL' || i.decision === query.decision) }));
    const { container } = render(<MonitoringPanel />);
    expect(screen.getByRole('heading', { name: 'Agent 诊断' })).toBeInTheDocument();
    expect(screen.getByText('实时监测 Bot 任务执行状态，诊断会话异常，助力“罢工”的 Bot 恢复运行')).toBeInTheDocument();
    const filters = within(await screen.findByRole('group', { name: '诊断结果筛选' }));
    await filters.findByRole('button', { name: '全部 11' });
    expect(filters.getAllByRole('button').map(button => button.textContent)).toEqual(['异常告警 3', '诊断失败 1', '全部 11']);
    expect(container.querySelectorAll('.record')).toHaveLength(3);
    fireEvent.click(filters.getByRole('button', { name: '全部 11' }));
    await waitFor(() => expect(container.querySelectorAll('.record')).toHaveLength(11));
    expect(filters.getByRole('button', { name: '全部 11' })).toHaveAttribute('aria-pressed', 'true');
    expect(container.querySelectorAll('.record')).toHaveLength(11);
    expect(container.querySelectorAll('.decision-symbol.pass')).toHaveLength(7);
    expect(api.targetDiagnoses.mock.lastCall?.[1].decision).toBe('ALL');
  });
  it.each([['异常告警', 'ALERT'], ['诊断失败', 'UNRESOLVED']])('resets page for %s while preserving other filters', async (label, decision) => {
    render(<MonitoringPanel />);
    await screen.findByText('1 / 2 页');
    fireEvent.change(screen.getByLabelText('搜索诊断记录'), { target: { value: 'trace' } });
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1].keyword).toBe('trace'));
    await screen.findByText('1 / 2 页');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('2 / 2 页');
    const previous = api.targetDiagnoses.mock.lastCall?.[1];
    fireEvent.click(screen.getByRole('button', { name: `${label} 10` }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toEqual({ ...previous, decision, page: 1 }));
    expect(await screen.findByRole('button', { name: `${label} 10` })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '全部 30' })).toHaveAttribute('aria-pressed', 'false');
  });
  it('preserves historical records after monitoring is disabled', async () => {
    render(<MonitoringPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    api.targetStatus.mockResolvedValue({ ...option('bot-te'), enrollmentState: 'NOT_ENROLLED', monitoring: null,
      configuration: { diagnosisEnabled: false, recoveryEnabled: false, version: 2 } });
    api.targetDiagnoses.mockClear();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(api.targetDiagnoses).toHaveBeenCalled());
    expect(screen.queryByText('诊断监控已关闭')).not.toBeInTheDocument();
    expect(api.targetDiagnoses).toHaveBeenCalled();
    expect(screen.getAllByText('trace-1').length).toBeGreaterThan(0);
  });

  it('preserves completed PASS attribution without a redundant policy row', async () => {
    api.targetDiagnoses.mockResolvedValue({ ...page(), items: [{ ...item,
      schemaVersion: 'claw-monitoring/diagnosis-event/v4', decision: 'PASS', handlerName: 'COMPLETED' }] });
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    expect(screen.queryByText(/告警判定：|统一口径 v1/)).not.toBeInTheDocument();
    expect(screen.getByText('TC 故障标签').nextElementSibling).toHaveTextContent('TC.MCP.DATA');
    expect(screen.getByText('诊断置信度').nextElementSibling).toHaveTextContent('86.0%');
    expect(screen.getByText('任务是否完成').nextElementSibling).toHaveTextContent('是');
    expect(screen.getByText('是否人工纠错').nextElementSibling).toHaveTextContent('是');
  });
  it('does not display failed placeholder tags as confirmed user labels', async () => {
    api.targetDiagnoses.mockResolvedValue({ ...page(), items: [{ ...item,
      schemaVersion: 'claw-monitoring/diagnosis-event/v4', decision: 'UNRESOLVED',
      handlerName: null, humanIntervention: false }] });
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: /诊断失败.*session-1/ }));
    expect(screen.getByText('任务是否完成').nextElementSibling).toHaveTextContent('未判定');
    expect(screen.getByText('是否人工纠错').nextElementSibling).toHaveTextContent('未判定');
  });

  it.each([
    ['COMPLETED', '是'], ['NOT_COMPLETED', '否'], [null, '未知'], ['historical-handler', '未知'],
  ])('displays task completion for %s without treating old handler data as completion', async (handlerName, label) => {
    api.targetDiagnoses.mockResolvedValue({ ...page(), items: [{ ...item, handlerName }] });
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    const field = screen.getByText('任务是否完成').parentElement!;
    expect(field.querySelector('dd')).toHaveTextContent(label!);
    expect(screen.queryByText('处理人')).not.toBeInTheDocument();
    await waitFor(() => expect(sessionRecoveryApi.list).toHaveBeenCalled());
  });
  it('links the diagnosis to its recovery task and shows its current status without creating a task', async () => {
    vi.mocked(sessionRecoveryApi.list).mockResolvedValue({ items: [
      { task_id: 'SR-first', status: 'waiting_owner', phase: 'plan', effect: 'unknown' },
    ] });
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    const first = await screen.findByRole('link', { name: /查看自愈任务.*等待方案确认.*SR-first/ });
    expect(first).toHaveAttribute('href', '/insight?module=monitoring&recoveryTaskId=SR-first');
    expect(screen.getAllByRole('link', { name: /查看自愈任务/ })).toHaveLength(1);
    expect(first).toHaveAttribute('title', 'SR-first');
    expect(sessionRecoveryApi.list).toHaveBeenCalledWith('diag-1', expect.any(AbortSignal));
  });
  it('shows 20 summaries without recovery requests, then reads only the selected task', async () => {
    const summary = { kind: 'task', taskId: 'task-12', status: 'completed', phase: 'verify', effect: 'unknown', effectSource: 'task', completionReason: 'user_continued' } as const;
    const items = Array.from({ length: 20 }, (_, i) => ({ ...item, diagnosisId: `event-${i}`, sessionId: `session-${i}`, recoverySummary: { ...summary, taskId: `task-${i}` } }));
    api.targetDiagnoses.mockResolvedValue({ ...page(), items });
    vi.mocked(sessionRecoveryApi.detail).mockResolvedValue({ taskId: 'task-12', request: { event_id: 'event-12' }, status: summary.status, phase: summary.phase, completionReason: summary.completionReason } as Awaited<ReturnType<typeof sessionRecoveryApi.detail>>);
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    const row = (await screen.findByTitle('session-12')).closest('button')!;
    expect(within(row).getByText('已让路')).toBeVisible();
    expect(row).not.toHaveTextContent('效果未确认');
    expect(sessionRecoveryApi.list).not.toHaveBeenCalled(); expect(sessionRecoveryApi.detail).not.toHaveBeenCalled();
    fireEvent.click(row);
    expect(await screen.findByRole('link', { name: '查看自愈任务 已让路 task-12' })).toHaveAttribute('title', 'task-12');
    expect(sessionRecoveryApi.detail).toHaveBeenCalledExactlyOnceWith('task-12', expect.any(AbortSignal));
    expect(sessionRecoveryApi.list).not.toHaveBeenCalled();
  });
  it('distinguishes waiting for the first check from never enrolled', async () => {
    api.targetStatus.mockResolvedValue({ ...option('bot-te'), enrollmentState: 'NOT_ENROLLED', monitoring: null, configuration: { diagnosisEnabled: true } });
    api.targetDiagnoses.mockResolvedValue({ ...page(), total: 0, items: [], counts: { all: 0, alert: 0, pass: 0, unresolved: 0 } });
    render(<MonitoringPanel />);
    await screen.findByRole('heading', { name: '等待首次诊断检查' });
    expect(screen.queryByRole('region', { name: '未接入诊断' })).toBeNull();
    expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled();
  });
  it('retries failed recovery-link reads instead of presenting the error as no task', async () => {
    vi.mocked(sessionRecoveryApi.list).mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ items: [
      { task_id: 'SR-retried', status: 'running', phase: 'assess', effect: 'unknown' },
    ] });
    render(<MemoryRouter><MonitoringPanel /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    await screen.findByText('自愈任务暂时无法读取。');
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await screen.findByRole('link', { name: /查看自愈任务.*执行中.*SR-retried/ });
    expect(sessionRecoveryApi.list).toHaveBeenCalledTimes(2);
  });
  it('updates the empty progress cell from the selected Bot configuration on refresh', async () => {
    const configured = (recoveryEnabled: boolean) => ({ ...option('bot-te'), configuration: { diagnosisEnabled: true, recoveryEnabled, version: 1 } });
    api.targetStatus.mockResolvedValue(configured(false));
    api.targetDiagnoses.mockResolvedValue({ ...page(), items: [{ ...item, recoverySummary: { kind: 'none' } }] });
    render(<MonitoringPanel />);
    expect(await screen.findByText('未开启自愈')).toHaveClass('diagnosis-badge', 'neutral');
    api.targetStatus.mockResolvedValue(configured(true));
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(screen.queryByText('未开启自愈')).toBeNull());
    expect(screen.getByRole('button', { name: /session-1/ })).toHaveTextContent('—');
    expect(sessionRecoveryApi.detail).not.toHaveBeenCalled();
    expect(sessionRecoveryApi.list).not.toHaveBeenCalled();
  });
  it('orders the collapsed columns and keeps identifiers, TC label and times in the detail rather than the expanded heading', async () => {
    render(<MonitoringPanel />);
    const row = await screen.findByRole('button', { name: /session-1/ });
    const columns = document.querySelectorAll('.diagnosis-columns > span');
    expect(Array.from(columns, cell => cell.textContent).filter(Boolean)).toEqual(['诊断结论', 'Session ID', '自愈进展']);
    expect(Array.from(row.children).slice(0, 3).map(cell => cell.className)).toEqual(['record-main', 'diagnosis-session', 'diagnosis-progress']);
    fireEvent.click(row);
    expect(row).toHaveAccessibleName('外部服务异常 · 数据获取失败');
    expect(screen.getByText('TC 故障标签').nextElementSibling).toHaveTextContent('TC.MCP.DATA');
    expect(screen.getByText('会话时间', { selector: 'dt' }).nextElementSibling).toHaveTextContent('2026-09-09');
    expect(screen.getByRole('button', { name: '复制Trace ID' })).toBeVisible();
  });

  it('keeps the Bot picker separate from onboarding and does not load nonexistent records', async () => {
    api.targetStatus.mockResolvedValue({ ...option('bot-te'), enrollmentState: 'NOT_ENROLLED', monitoring: null,
      hasDiagnosisHistory: false, configuration: { diagnosisEnabled: false } });
    const settings = vi.fn(); render(<MonitoringPanel isAdmin onOpenSettings={settings} />);
    await screen.findByRole('heading', { name: '此 Bot 尚未开启诊断' });
    expect(screen.queryByRole('region', { name: '诊断记录' })).toBeNull();
    expect(screen.queryByRole('button', { name: '刷新' })).toBeNull();
    fireEvent.click(screen.getByText('前往诊断监控设置')); expect(settings).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    expect(screen.getByRole('button', { name: '诊断 Bot' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '全部 Bot' })).toBeNull();
    expect(api.targetDiagnoses).not.toHaveBeenCalled();
  });
  it('defaults to all dates and alerts across Beijing midnight', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-31T15:59:59Z'));
    const first = render(<MonitoringPanel />);
    await act(async () => {});
    expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ startDate: '', endDate: '', decision: 'ALERT', page: 1, pageSize: 20 });
    expect(screen.getByLabelText('每页条数')).toHaveValue('20');
    first.unmount();
    vi.setSystemTime(new Date('2026-08-31T16:00:01Z'));
    render(<MonitoringPanel />);
    await act(async () => {});
    expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ startDate: '', endDate: '', pageSize: 20 });
    fireEvent.click(screen.getByRole('button', { name: '选择会话时间范围' }));
    fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
    await act(async () => {});
    expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ startDate: '', endDate: '', pageSize: 20 });
  });
  it('loads discovered IDs, expands diagnosis safely, and omits unsupported actions', async () => {
    const { container } = render(<MonitoringPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    expect(screen.getByText('是否人工纠错').nextElementSibling).toHaveTextContent('是');
    expect(screen.getByText('诊断置信度').nextElementSibling).toHaveTextContent('86.0%');
    expect(screen.getByText('<script>alert(1)</script>')).toBeInTheDocument();
    expect(container.querySelector('script')).toBeNull();
    expect(screen.queryByText('监控正常')).not.toBeInTheDocument();
    expect(screen.queryByText(/通知状态|添加 Bot|数据源|已通知钉钉/)).not.toBeInTheDocument();
  });
  it('paginates and resets page on filter, size, or bot changes', async () => {
    render(<MonitoringPanel />);
    await screen.findByRole('button', { name: /外部服务异常/ });
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1].page).toBe(2));
    await screen.findByRole('button', { name: '异常告警 10' });
    fireEvent.click(screen.getByRole('button', { name: '异常告警 10' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ decision: 'ALERT', page: 1 }));
    fireEvent.change(screen.getByLabelText('每页条数'), { target: { value: '20' } });
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1].pageSize).toBe(20));
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    fireEvent.click(await screen.findByRole('button', { name: /^bot-oc.*监控中/ }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[0]).toBe('bot-oc'));
    await act(async () => {});
  });
  it('applies dates atomically, rejects reversed drafts and cancels without requests', async () => {
    render(<MonitoringPanel />);
    await screen.findByRole('region', { name: '诊断记录' });
    fireEvent.click(screen.getByRole('button', { name: '选择会话时间范围' }));
    const calls = api.targetDiagnoses.mock.calls.length;
    fireEvent.input(screen.getByLabelText('开始日期'), { target: { value: '2026-09-10' } });
    fireEvent.input(screen.getByLabelText('结束日期'), { target: { value: '2026-09-09' } });
    expect(screen.getByText(/开始日期不能晚于/)).toBeInTheDocument();
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(calls);
    expect(screen.getByRole('button', { name: '应用' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(calls);
    fireEvent.click(screen.getByRole('button', { name: '选择会话时间范围' }));
    expect(screen.getByLabelText('开始日期')).toHaveValue('');
    fireEvent.input(screen.getByLabelText('开始日期'), { target: { value: '2026-09-01' } });
    fireEvent.input(screen.getByLabelText('结束日期'), { target: { value: '2026-09-10' } });
    fireEvent.click(screen.getByRole('button', { name: '应用' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ startDate: '2026-09-01', endDate: '2026-09-10', page: 1 }));
    expect(screen.queryByLabelText('开始日期')).not.toBeInTheDocument();
  });
  it('ignores late responses for the previous bot even if transport ignores abort', async () => {
    const old = deferred<DiagnosisPage>();
    api.targetDiagnoses.mockImplementation(botId => botId === 'bot-te' ? old.promise : Promise.resolve({ ...page(botId), items: [{ ...item, diagnosisId: 'oc', sessionId: 'session-new' }] }));
    render(<MonitoringPanel />);
    await screen.findByRole('region', { name: '诊断记录' });
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    fireEvent.click(await screen.findByRole('button', { name: /^bot-oc.*监控中/ }));
    await screen.findByText('session-new');
    await act(async () => old.resolve(page()));
    expect(screen.queryByText('trace-1')).not.toBeInTheDocument();
    expect(screen.getByText('session-new')).toBeInTheDocument();
  });
  it('retains expanded records on refresh failure and marks status as not updated', async () => {
    render(<MonitoringPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    api.targetStatus.mockRejectedValue({ status: 503 }); api.targetDiagnoses.mockRejectedValue({ status: 503 });
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await screen.findByRole('alert');
    expect(screen.queryByText('监控正常')).not.toBeInTheDocument();
    expect(screen.getByText(/当前保留上次结果/)).toBeInTheDocument();
    expect(screen.getByText('是否人工纠错')).toBeInTheDocument();
    expect(screen.queryByText('没有符合当前条件的诊断记录。')).not.toBeInTheDocument();
  });
  it('distinguishes an empty bot list from service failure', async () => {
    api.options.mockRejectedValueOnce({ status: 503 });
    render(<MonitoringPanel />);
    await screen.findByText('监控服务暂不可用，请稍后重试。');
    expect(screen.queryByText('未找到可查看的 Bot。')).not.toBeInTheDocument();
    api.options.mockResolvedValue({ items: [] });
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await screen.findByText('未找到可查看的 Bot。');
    expect(api.targetDiagnoses).not.toHaveBeenCalled();
  });
  it('discovers bots when opening and on manual refresh without losing selection', async () => {
    render(<MonitoringPanel />);
    await screen.findByRole('region', { name: '诊断记录' });
    api.options.mockResolvedValue({ items: [option('bot-new'), option('bot-te')], nextCursor: null });
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    fireEvent.click(await screen.findByRole('button', { name: /^bot-new.*监控中/ }));
    await waitFor(() => expect(api.targetStatus.mock.lastCall?.[0]).toBe('bot-new'));
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(api.options).toHaveBeenCalledTimes(3));
    expect(screen.getByRole('button', { name: '监控 Bot bot-new' })).toBeInTheDocument();
  });
  it('discovers the first bot when an initially empty list is refreshed', async () => {
    api.options.mockResolvedValueOnce({ items: [], nextCursor: null });
    render(<MonitoringPanel />);
    await screen.findByText('未找到可查看的 Bot。');
    expect(api.targetStatus).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(api.targetStatus.mock.lastCall?.[0]).toBe('bot-te'));
  });
  it('polls only while visible and stops after unmount; keyword is debounced', async () => {
    vi.useFakeTimers();
    const mounted = render(<MonitoringPanel />);
    await act(async () => {});
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(2);
    fireEvent.change(screen.getByLabelText('搜索诊断记录'), { target: { value: ' trace ' } });
    await act(async () => { await vi.advanceTimersByTimeAsync(300); });
    expect(api.targetDiagnoses.mock.lastCall?.[1].keyword).toBe('trace');
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    fireEvent(document, new Event('visibilitychange'));
    const n = api.targetDiagnoses.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(n);
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    await act(async () => fireEvent(document, new Event('visibilitychange')));
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(n + 1);
    mounted.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(n + 1);
  });
  it('uses Beijing calendar dates for presets across a UTC day and month boundary', () => {
    const now = new Date('2026-08-31T17:00:00Z');
    expect(beijingDateRange(1, now)).toEqual({ startDate: '2026-09-01', endDate: '2026-09-01' });
    expect(beijingDateRange(7, now)).toEqual({ startDate: '2026-08-26', endDate: '2026-09-01' });
  });
  it('supports quick ranges and clearing an empty filtered result', async () => {
    api.targetDiagnoses.mockResolvedValue({ ...page(), items: [], total: 0, totalPages: 0 });
    render(<MonitoringPanel />);
    await screen.findByText('没有符合当前条件的诊断记录。');
    fireEvent.click(screen.getByRole('button', { name: '选择会话时间范围' }));
    fireEvent.click(screen.getByRole('button', { name: '近 7 天' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject(beijingDateRange(7)));
    fireEvent.click(await screen.findByRole('button', { name: '清空筛选条件' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ startDate: '', endDate: '', keyword: '', decision: 'ALL', page: 1 }));
  });
  it('closes menus with Escape and restores trigger focus', async () => {
    render(<MonitoringPanel />);
    await screen.findByRole('region', { name: '诊断记录' });
    const button = screen.getByRole('button', { name: '监控 Bot bot-te' });
    fireEvent.click(button);
    expect(await screen.findByRole('button', { name: /^bot-oc.*监控中/ })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('button', { name: /^bot-oc.*监控中/ })).not.toBeInTheDocument();
    expect(button).toHaveFocus();
  });
  it('keeps the collapsed row concise and handles clipboard failure explicitly', async () => {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) } });
    render(<MonitoringPanel />);
    const record = await screen.findByRole('button', { name: /外部服务异常/ });
    expect(record).toHaveTextContent('未获取到结果');
    expect(record).toHaveTextContent('2026-09-09');
    expect(record).not.toHaveTextContent('人工纠错：是');
    expect(record).not.toHaveTextContent('告警');
    fireEvent.click(record);
    fireEvent.click(screen.getByRole('button', { name: '复制Trace ID' }));
    await screen.findByText('未能访问剪贴板，请选择并复制上方标识。');
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('trace-1');
  });

  it('jumps beyond five pages using server pagination and hides old rows while loading', async () => {
    const pending = deferred<DiagnosisPage>();
    api.targetDiagnoses.mockImplementation((botId, query) => query.page === 18 ? pending.promise : Promise.resolve({ ...page(botId), total: 400, totalPages: 20, page: query.page }));
    render(<MonitoringPanel />);
    await screen.findByText('1 / 20 页');
    await waitFor(() => expect(screen.getByRole('button', { name: '跳转' })).toBeEnabled());
    fireEvent.change(screen.getByLabelText('跳转页码'), { target: { value: '18' } });
    expect(api.targetDiagnoses).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '跳转' }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ page: 18, pageSize: 20 }));
    expect(screen.queryByText('trace-1')).not.toBeInTheDocument();
    expect(screen.queryByText('18 / 20 页')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '末页' })).toBeDisabled();
    await act(async () => pending.resolve({ ...page(), page: 18, total: 400, totalPages: 20 }));
    expect(screen.getByText('18 / 20 页')).toBeInTheDocument();
    expect(screen.getByText('第 341–341 条，共 400 条')).toBeInTheDocument();
  });
  it('corrects a shrinking dataset at most once, including across later polling', async () => {
    vi.useFakeTimers();
    api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page, total: 400, totalPages: 20 }));
    render(<MonitoringPanel />); await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: '末页' })); await act(async () => {});
    expect(screen.getByText('20 / 20 页')).toBeInTheDocument();
    api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page, items: [], total: query.page === 20 ? 60 : 20, totalPages: query.page === 20 ? 3 : 1 }));
    api.targetDiagnoses.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(api.targetDiagnoses.mock.calls.map(call => call[1].page)).toEqual([20, 3]);
    expect(screen.getByRole('button', { name: '返回首页' })).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(api.targetDiagnoses.mock.calls.map(call => call[1].page)).toEqual([20, 3, 3]);
    fireEvent.click(screen.getByRole('button', { name: '返回首页' })); await act(async () => {});
    expect(api.targetDiagnoses.mock.lastCall?.[1].page).toBe(1);
  });
  it('normalizes an emptied later page to internal page one and shows zero of zero', async () => {
    api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page }));
    render(<MonitoringPanel />); await screen.findByText('1 / 2 页');
    fireEvent.click(screen.getByRole('button', { name: '末页' })); await screen.findByText('2 / 2 页');
    api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page, items: [], total: 0, totalPages: 0 }));
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await screen.findByText('0 / 0 页');
    expect(api.targetDiagnoses.mock.calls.slice(-2).map(call => call[1].page)).toEqual([2, 1]);
    expect(screen.getByLabelText('跳转页码')).toBeDisabled();
  });
  it('retains current page, expanded rows, jump draft and focus during background polling', async () => {
    vi.useFakeTimers();
    api.targetDiagnoses.mockImplementation(async (botId, query) => ({ ...page(botId), page: query.page }));
    render(<MonitoringPanel />); await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: '末页' })); await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: /外部服务异常/ }));
    const input = screen.getByLabelText('跳转页码'); input.focus(); fireEvent.change(input, { target: { value: '1' } });
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(api.targetDiagnoses.mock.lastCall?.[1].page).toBe(2);
    expect(screen.getByText('是否人工纠错')).toBeInTheDocument();
    expect(input).toHaveFocus(); expect(input).toHaveValue('1');
  });
  it('resets to page one after size/target changes but preserves the chosen page size', async () => {
    render(<MonitoringPanel />); await screen.findByText('1 / 2 页');
    fireEvent.click(screen.getByRole('button', { name: '末页' })); await screen.findByText('2 / 2 页');
    fireEvent.change(screen.getByLabelText('每页条数'), { target: { value: '50' } });
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ page: 1, pageSize: 50 }));
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    fireEvent.click(await screen.findByRole('button', { name: /^bot-oc.*监控中/ }));
    await waitFor(() => expect(api.targetDiagnoses.mock.lastCall?.[0]).toBe('bot-oc'));
    expect(api.targetDiagnoses.mock.lastCall?.[1]).toMatchObject({ page: 1, pageSize: 50 });
  });
  it('does not display zero results or the previous page when a new page request fails', async () => {
    render(<MonitoringPanel />); await screen.findByText('1 / 2 页');
    api.targetDiagnoses.mockRejectedValue({ status: 503 });
    fireEvent.click(screen.getByRole('button', { name: '末页' }));
    await screen.findByText(/监控服务暂不可用/);
    expect(screen.queryByText('trace-1')).not.toBeInTheDocument();
    expect(screen.queryByText('共 0 条')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  });

  it('clears selected identity, expanded records and summaries immediately after a denied selector refresh', async () => {
    render(<MonitoringPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /外部服务异常/ }));
    api.options.mockRejectedValue({ status: 401 });
    fireEvent.click(screen.getByRole('button', { name: '监控 Bot bot-te' }));
    await waitFor(() => expect(screen.queryByText('是否人工纠错')).not.toBeInTheDocument());
    expect(screen.queryByText('trace-1')).not.toBeInTheDocument();
    expect(screen.queryByText('监控正常')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '监控 Bot bot-te' })).not.toBeInTheDocument();
    expect(screen.getAllByText('登录状态已失效，请重新登录后刷新。').length).toBeGreaterThan(0);
  });
  it('loads history for a directory Bot without a prior check', async () => {
    api.targetStatus.mockResolvedValue({ ...option('bot-te'), enrollmentState: 'NOT_ENROLLED', monitoring: null });
    render(<MonitoringPanel />);
    await screen.findByRole('button', { name: /外部服务异常/ });
    expect(api.targetDiagnoses).toHaveBeenCalled();
    expect(screen.getByLabelText('诊断记录分页')).toBeInTheDocument();
    expect(api.enroll).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '加入监控' })).not.toBeInTheDocument();
  });

  it('removes cached history if enrollment disappears between status and diagnosis requests', async () => {
    vi.useFakeTimers();
    render(<MonitoringPanel />); await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: /外部服务异常/ }));
    api.targetDiagnoses.mockRejectedValue({ status: 409, body: JSON.stringify({ error: { code: 'MONITORING_NOT_ENROLLED' } }) });
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(screen.getByRole('alert')).toHaveTextContent('监控配置已变更');
    expect(screen.queryByText('是否人工纠错')).not.toBeInTheDocument();
    expect(screen.queryByText('trace-1')).not.toBeInTheDocument();
    expect(screen.getByLabelText('诊断记录分页')).toBeInTheDocument();
    expect(api.enroll).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '加入监控' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '未接入诊断' })).not.toBeInTheDocument();
  });

});
