import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import RunDetail from '../../web/pages/RunDetail'
import NotificationDetail from '../../web/pages/NotificationDetail'
import NotificationNodeDetails from '../../web/components/NotificationNodeDetails'
import NotificationPanel from '../../web/components/dingtalk-notifications/NotificationPanel'
import NodePropertyPanel from '../../web/components/NodePropertyPanel'
import { useEditorStore } from '../../web/editor/store'
import { AUDIT, businessNotification, FLOW, json, LIST, notificationNode, NOW } from '../../web/components/__tests__/notification-fixtures'
import './style.css'

// Only fixture API envelopes: no original fetch fallback, services, sends or auth bypass in production.
const state = new URLSearchParams(location.search).get('state') ?? 'ready'
const spec = { id: 'notification-workflow', title: '流程结果通知', version: '1', nodes: [
  { id: 'check', title: '检查数据', phase: 'P1', executor: { type: 'cli-script', command: '' } },
  { id: 'inform', title: '通知结果', phase: 'P1', dependsOn: ['check'], executor: {
    type: 'notification', title: '检查完成通知', summary: '检查结果已保存，可查看发送记录。',
    fields: [{ label: '结果', value: '检查完成' }], content: '这是一条本地测试消息，不会实际发送。',
    recipients: { users: [{ empId: 'test-person', name: '收件人 A' }], groups: [{ conversationId: 'test-group', name: '通知测试群' }] },
  } },
] }
const notice = businessNotification({ snapshot: { ...businessNotification().snapshot,
  summary: '检查结果已保存，可查看发送记录。', content: '这是一条本地测试消息，不会实际发送。' } })
const run = { flow_id: FLOW, workflow_id: spec.id, workflow_title: spec.title, status: 'failed', node_count: 2,
  succeeded_count: 1, failed_count: 1, started_at: NOW, completed_at: NOW + 4000, duration_ms: 4000,
  evolution_analysis_status: 'none', input_json: null, params_json: null, origin_bot_id: null, origin_user_id: 'fixture-reader',
  total_tokens: 0, trigger_type: 'manual', source: 'fixture', purpose: 'production' }
const nodes = [notificationNode({ node_id: 'check', node_title: '检查数据', executor_type: 'cli-script' }), notificationNode({ node_title: '通知结果', status: 'failed', error_text: '群目标受理状态未知；不会自动重发。', output_json: '{"acceptedTargets":1,"unknownTargets":1}' })]
const audit = { notificationId: 'approval-audit', title: '历史审批通知（保留原审计）', purpose: 'approval', nodeId: 'legacy-review', cardId: null,
  targetType: 'user', recipients: ['test-audit-person'], attempts: [], canQuery: false, canResend: false }

globalThis.fetch = async (input, init) => {
  const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, location.origin)
  if (init?.method && init.method !== 'GET') return json({ error: 'Fixture: writes and sends disabled' }, 405)
  const path = url.pathname
  const businessPath = path === LIST || path.startsWith('/api/notifications/')
  if (businessPath && state === 'loading') return new Promise(() => {})
  if (businessPath && state === 'forbidden') return json({ error: 'Forbidden' }, 403)
  if (businessPath && state === 'error') return json({ error: 'Fixture read failed' }, 500)
  if (path === LIST) return json({ notifications: state === 'empty' ? [] : [notice] })
  if (path === '/api/notifications/notice-1') return state === 'empty' ? json({ error: 'Not found' }, 404) : json({ notification: notice })
  if (path === AUDIT) return json({ items: state === 'empty' ? [] : [audit, { ...audit, notificationId: notice.notificationId, title: 'duplicate audit must be hidden' }] })
  if (path === `/api/runs/${FLOW}`) return json({ run, nodes, events: [] })
  if (path === `/api/workflows/${spec.id}`) return json(spec)
  if (path === `/api/approval/by-flow/${FLOW}`) return json({ items: [] })
  if (path.endsWith('/interventions')) return json({ availableInterventions: [] })
  if (path === '/api/evolve/diagnoses') return json({ diagnoses: [], total: 0 })
  if (path === '/api/evolve/suggestions') return json({ suggestions: [], total: 0 })
  if (path.endsWith('/analysis-result')) return json({ analysis: null })
  if (path === '/api/auth/me') return json({ user: null })
  if (path.endsWith('/logs')) return json({ logs: [], total: 0 })
  if (path.endsWith('/events')) return json([])
  return json({ error: `Unconfigured fixture request: ${path}` }, 404)
}
useEditorStore.getState().loadSpec(spec)
useEditorStore.getState().selectNode('inform')
const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
createRoot(document.getElementById('root')!).render(<QueryClientProvider client={client}><BrowserRouter>
  <aside className="flex flex-wrap items-center gap-4 border-b border-border bg-card px-5 py-2 text-xs text-muted-foreground" aria-label="本地 fixture 导航">
    <strong>仅本地 mock · 真实组件 · 禁止发送</strong><Link to={`/runs/${FLOW}`}>RunDetail</Link><Link to="/panel">通知 tab 组件</Link>
    <Link to="/node">通知节点详情</Link><Link to="/notifications/notice-1">只读详情</Link><Link to="/editor-fixture">通知 Editor 字段</Link>
  </aside>
  <Routes><Route path="/" element={<Navigate to={`/runs/${FLOW}`} replace />} />
    <Route path="/runs/:flowId" element={<RunDetail />} /><Route path="/notifications/:id" element={<NotificationDetail />} />
    <Route path="/panel" element={<div className="mx-auto max-w-5xl p-6"><NotificationPanel flowId={FLOW} /></div>} />
    <Route path="/node" element={<div className="mx-auto max-w-5xl p-6"><NotificationNodeDetails flowId={FLOW} nodeId="inform" /></div>} />
    <Route path="/editor-fixture" element={<div className="mx-auto flex max-w-3xl justify-end p-6"><NodePropertyPanel /></div>} />
  </Routes>
</BrowserRouter></QueryClientProvider>)
