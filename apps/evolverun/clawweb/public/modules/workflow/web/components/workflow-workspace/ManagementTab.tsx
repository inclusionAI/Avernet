import { workflowVersionSourceLabel } from '../../utils/workflow-version-source'
import type { WorkflowVersionSource } from '../../../server/contracts/workflow-version-source'
import { useState } from 'react'
import { useClientUser } from '@avernet/clawweb-shared/web/hooks/useClientUser'
import { useWorkflowHistory, useDeleteWorkflow, useRestoreWorkflowVersion, useFacadeBindings, useWorkflowAccess } from '../../api/hooks'
import { deleteWorkflowErrorMessage } from '../../api/useDeleteWorkflow'
import { formatTimeShort } from '../../utils/time'
import PermissionPanel from '../PermissionPanel'
import FacadePanel from '../FacadePanel'
import NotificationPanel from '../NotificationPanel'
import HttpCallbackPanel from '../HttpCallbackPanel'
import AutoAnalysisPanel from './AutoAnalysisPanel'

function SectionCard({
  title,
  children,
}: {
  title: string
  children: React.ReactNode
}) {
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4">
      <h3 className="text-sm font-medium text-slate-900">{title}</h3>
      <div className="mt-3">{children}</div>
    </section>
  )
}

type SettingsTab = 'permissions' | 'facades' | 'automation' | 'notification' | 'callback'

const SETTINGS_TABS: { key: SettingsTab; label: string }[] = [
  { key: 'permissions', label: '权限' },
  { key: 'facades', label: '命令' },
  { key: 'automation', label: '自动化设置' },
  { key: 'notification', label: '通知' },
  { key: 'callback', label: '回调' },
]

const DEFAULT_VISIBLE_HISTORY_COUNT = 5
const DELETE_NOTICE = '仅删除未发布的草稿和相关配置，保留 Git Pack。删除后无法恢复，可能无法使用相同 ID 重建工作流。'

function deleteBlockedReason(workflowId: string, query: ReturnType<typeof useWorkflowHistory>) {
  if (query.isLoading || query.isFetching) return '正在核对版本历史，暂不能删除。'
  const { data } = query
  if (query.isError || query.isPaused || query.isPlaceholderData || data?.workflowId !== workflowId
    || !Array.isArray(data.history) || data.active === undefined) {
    return '无法确认版本历史，请重新加载后再删除。'
  }
  if (data.history.length > 0 || data.active !== null) return '已有版本记录或生效版本，不能直接删除。'
  return null
}

interface ManagementTabProps {
  workflowId: string
  workflowTitle: string | null
  onDeleted: () => void
}

export default function ManagementTab({ workflowId, workflowTitle, onDeleted }: ManagementTabProps) {
  const [settingsTab, setSettingsTab] = useState<SettingsTab>('permissions')
  const [expandedHistoryWorkflowId, setExpandedHistoryWorkflowId] = useState<string | null>(null)

  const { user } = useClientUser()
  const deleteMutation = useDeleteWorkflow()
  // onDeleted may still be loading the next workflow when the deleted draft leaves the cache.
  const queryId = deleteMutation.isSuccess && deleteMutation.variables === workflowId ? null : workflowId
  const { data: access, isLoading: accessLoading } = useWorkflowAccess(queryId)
  const historyQuery = useWorkflowHistory(queryId)
  const { data, isLoading, isError, error, refetch } = historyQuery
  const { data: allFacades, refetch: refetchFacades } = useFacadeBindings()
  const restoreMutation = useRestoreWorkflowVersion()

  if (queryId === null) return null

  const history = Array.isArray(data?.history) ? data.history : []
  const showAllHistory = expandedHistoryWorkflowId === workflowId
  const visibleHistory = showAllHistory
    ? history
    : history.slice(0, DEFAULT_VISIBLE_HISTORY_COUNT)
  const hiddenHistoryCount = Math.max(0, history.length - DEFAULT_VISIBLE_HISTORY_COUNT)
  const facades = (allFacades ?? []).filter((f) => f.workflowId === workflowId)
  const canEdit = access?.canEdit === true
  const canManageSettings = user?.isAdmin === true || canEdit
  const deleteReason = deleteBlockedReason(workflowId, historyQuery)
  const deleteDisabled = !canEdit || deleteMutation.isPending || !!deleteReason

  const handleDelete = () => {
    if (deleteDisabled) return
    const name = workflowTitle ? `${workflowTitle}（${workflowId}）` : workflowId
    if (!window.confirm(`确定删除工作流「${name}」吗？\n${DELETE_NOTICE}`)) return
    deleteMutation.mutate(workflowId, {
      onSuccess: () => onDeleted(),
      onError: (err) => alert(deleteWorkflowErrorMessage(err)),
    })
  }

  const handleRollback = (version: number, deployNumber: number) => {
    if (!window.confirm(`确定回滚到版本 ${version}（deploy #${deployNumber}）吗？这将保存为新的部署记录。`)) return
    restoreMutation.mutate(
      { workflowId, version },
      {
        onSuccess: () => alert('回滚成功，已生成新的部署记录'),
        onError: (err) => alert(`回滚失败：${err instanceof Error ? err.message : String(err)}`),
      },
    )
  }

  return (
    <div className="space-y-4">
      <SectionCard title="版本历史">
        {isError ? (
          <p className="text-sm text-red-600">
            加载失败：{error instanceof Error ? error.message : String(error)}
            <button onClick={() => void refetch()} className="ml-2 text-xs text-blue-600 hover:underline">
              重试
            </button>
          </p>
        ) : isLoading ? (
          <div className="flex items-center gap-2 text-sm text-gray-500">
            <div className="h-4 w-4 animate-spin rounded-full border-2 border-gray-200 border-t-blue-600" />
            加载版本历史中…
          </div>
        ) : history.length === 0 ? (
          <p className="text-sm text-gray-500">暂无版本历史</p>
        ) : (
          <div className="space-y-2">
            {visibleHistory.map((item, index) => {
              const isCurrent = index === 0
              return (
                <div
                  key={item.deployNumber}
                  className={`flex items-center justify-between rounded-lg border px-3 py-2.5 text-sm ${
                    isCurrent ? 'border-blue-200 bg-blue-50/50' : 'border-slate-200 bg-white'
                  }`}
                >
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-gray-900">
                        v{item.version} · deploy #{item.deployNumber}
                      </span>
                      {isCurrent && (
                        <span className="rounded-full bg-blue-100 px-2 py-0.5 text-[10px] font-medium text-blue-700">
                          当前
                        </span>
                      )}
                      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[10px] text-gray-600">
                        {item.action}
                      </span>
                    </div>
                    {item.action !== 'edit' && <p className="text-xs text-gray-600">{workflowVersionSourceLabel((item as typeof item & { source?: WorkflowVersionSource }).source)}</p>}
                    <p className="truncate text-xs text-gray-500">
                      {item.note || '无备注'} · {formatTimeShort(item.gmtCreate)}
                    </p>
                  </div>
                  {!isCurrent && canEdit && (
                    <button
                      onClick={() => handleRollback(item.version, item.deployNumber)}
                      disabled={restoreMutation.isPending}
                      className="ml-3 inline-flex items-center rounded-md border border-gray-300 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-700 shadow-sm transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {restoreMutation.isPending ? '回滚中…' : '回滚'}
                    </button>
                  )}
                </div>
              )
            })}
            {hiddenHistoryCount > 0 && (
              <button
                type="button"
                onClick={() => setExpandedHistoryWorkflowId(showAllHistory ? null : workflowId)}
                className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-3 py-2 text-xs font-medium text-slate-600 transition-colors hover:border-blue-200 hover:bg-blue-50/60 hover:text-blue-700"
              >
                {showAllHistory ? '收起历史版本' : `展开其余 ${hiddenHistoryCount} 个版本`}
                <span
                  aria-hidden="true"
                  className={`text-[10px] transition-transform ${showAllHistory ? 'rotate-180' : ''}`}
                >
                  ⌄
                </span>
              </button>
            )}
          </div>
        )}
      </SectionCard>

      {canManageSettings ? <SectionCard title="工作流设置">
        <div className="mb-4 flex items-center gap-1 border-b border-gray-200">
          {SETTINGS_TABS.map((tab) => (
            <button
              key={tab.key}
              onClick={() => setSettingsTab(tab.key)}
              className={`border-b-2 px-3 py-1.5 text-xs font-medium transition-colors ${
                settingsTab === tab.key
                  ? 'border-blue-600 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700'
              }`}
            >
              {tab.label}
              {tab.key === 'facades' && facades.length > 0 && (
                <span className="ml-1 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-blue-50 px-1 text-[10px] leading-none text-blue-600">
                  {facades.length}
                </span>
              )}
            </button>
          ))}
        </div>

        {settingsTab === 'permissions' && <PermissionPanel workflowId={workflowId} />}
        {settingsTab === 'facades' && (
          <FacadePanel
            workflowId={workflowId}
            facades={facades}
            onFacadeChanged={() => void refetchFacades()}
          />
        )}
        {settingsTab === 'automation' && <AutoAnalysisPanel key={workflowId} workflowId={workflowId} />}
        {settingsTab === 'notification' && <NotificationPanel workflowId={workflowId} />}
        {settingsTab === 'callback' && <HttpCallbackPanel workflowId={workflowId} />}
      </SectionCard> : (
        <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-500">
          {accessLoading ? '正在确认工作流权限…' : '当前账号拥有查看权限；配置、回滚和删除需要工作流编辑权限。'}
        </div>
      )}

      {canEdit && (
        <details className="group rounded-xl border border-slate-200 bg-white">
          <summary className="flex cursor-pointer list-none items-center justify-between px-4 py-3 text-sm font-medium text-slate-700 hover:bg-slate-50">
            高级操作
            <span className="text-xs text-slate-400 transition-transform group-open:rotate-180">⌄</span>
          </summary>
          <div className="flex items-center justify-between border-t border-slate-100 px-4 py-4">
            <div>
              <p className="text-sm font-medium text-slate-900">删除工作流</p>
              <p className="mt-0.5 text-xs text-slate-500">{deleteReason ?? DELETE_NOTICE}</p>
            </div>
            <button
              onClick={handleDelete}
              disabled={deleteDisabled}
              className="inline-flex items-center rounded-md border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-600 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {deleteMutation.isPending ? '删除中…' : '删除工作流'}
            </button>
          </div>
        </details>
      )}
    </div>
  )
}
