import { useState, useCallback, useEffect, useMemo, useId, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import { parseRunSnapshot } from './runSnapshot'
import { useParams, Link, useSearchParams } from 'react-router-dom'
import { useFlowRun, useDbWorkflow, useEvolveDiagnoses, useEvolveSuggestions, useAnalyzeRun, useResetAnalysisRun, useAnalysisProgress, useRunEvolutionAnalysis } from '../api/hooks'
import RunSummaryHeader from '../components/RunSummaryHeader'
import NodeExecutionList from '../components/NodeExecutionList'
import SubworkflowLinks, { SubworkflowProvider, UnattributedSubworkflowLinks } from '../components/SubworkflowLinks'
import RunDagSection from '../components/RunDagSection'
import ErrorState from '../components/ErrorState'
import AnalysisModal from '../components/AnalysisModal'
import InterventionPanel from '../components/InterventionPanel'
import AnalyzeRunBotModal from '../components/AnalyzeRunBotModal'
import RunEvolutionAnalysis from '../components/evolution/RunEvolutionAnalysis'
import AggregationProgress from '../components/workflow-workspace/AggregationProgress'
import type { RunEvolutionAnalysisResponse, WorkflowAnalysisProgressResponse } from '@avernet/clawweb-shared/web/api/client'
import type { FlowRun, NodeExecution, WorkflowNode } from '@avernet/clawweb-shared/web/types'
import RunArchivePanel from '../components/RunArchivePanel'
import DingTalkNotificationPanel from '../components/dingtalk-notifications/NotificationPanel'
import AutoHealPanel from '../components/AutoHealPanel'
import CompressionPanel from '../components/CompressionPanel'
import ApprovalPanel from '../components/ApprovalPanel'
import ApprovalSlidePanel from '../components/ApprovalSlidePanel'
import { useFlowApprovals, useWorkflowAccess } from '@avernet/clawweb-shared/web/api/hooks'
import type { ApprovalCardSummary } from '@avernet/clawweb-shared/web/api/client'
import type { SubworkflowGroupRef } from '../api/run-subworkflows'

type TabId = 'nodes' | 'archive' | 'dingtalk' | 'compression'

const ANALYSIS_STATUS_LABEL: Record<string, { label: string; cls: string }> = {
  analyzing: { label: '分析中', cls: 'bg-amber-50 text-amber-700' },
  completed: { label: '已分析', cls: 'bg-emerald-50 text-emerald-700' },
  failed: { label: '分析失败', cls: 'bg-red-50 text-red-700' },
  none: { label: '未分析', cls: 'bg-gray-100 text-gray-500' },
}

function AnalysisStatusBadge({ status }: { status?: string | null }) {
  const cfg = ANALYSIS_STATUS_LABEL[status ?? 'none'] ?? ANALYSIS_STATUS_LABEL.none
  return <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${cfg.cls}`}>{cfg.label}</span>
}

function formatAnalysisElapsed(elapsedMs: number): string {
  const seconds = Math.max(0, Math.floor(elapsedMs / 1000))
  if (seconds < 60) return `${seconds}秒`
  const minutes = Math.floor(seconds / 60)
  const remainder = seconds % 60
  return remainder > 0 ? `${minutes}分${remainder}秒` : `${minutes}分`
}

type RunDetailProps = { recoveryExecutionEnabled?: boolean }

export default function RunDetail({ recoveryExecutionEnabled = true }: RunDetailProps) {
  const { flowId } = useParams<{ flowId: string }>()
  const [searchParams] = useSearchParams()
  return <RunDetailContent key={flowId} flowId={flowId ?? ''} searchParams={searchParams} ancestors={flowId ? [flowId] : []} recoveryExecutionEnabled={recoveryExecutionEnabled} />
}

type RunDetailContentProps = RunDetailProps & { flowId: string; searchParams: URLSearchParams; ancestors: string[] }
type HistoricalSnapshot = { nodes: WorkflowNode[] | undefined; isError: boolean; flowId: string }

function ChildRunDetailContent(props: RunDetailContentProps) {
  const observerId = useId()
  const client = useQueryClient()
  const queryKey = ['child-run-workflow-snapshot', observerId, props.flowId] as const
  useEffect(() => () => {
    void client.cancelQueries({ queryKey, exact: true })
    client.removeQueries({ queryKey, exact: true })
  }, [client, observerId, props.flowId])
  const query = useQuery({
    queryKey,
    enabled: !!props.flowId,
    queryFn: async ({ signal }) => parseRunSnapshot(await fetchJson<unknown>(
      `/api/runs/${encodeURIComponent(props.flowId)}/workflow-snapshot`, { signal },
    )),
    retry: false,
    gcTime: 60_000,
  })
  return <RunDetailContent {...props} readOnly historicalSnapshot={{ nodes: query.isFetching ? undefined : query.data, isError: query.isError, flowId: props.flowId }} />
}

function RunDetailContent({ flowId, searchParams, ancestors, readOnly = false, historicalSnapshot, recoveryExecutionEnabled }: RunDetailContentProps & { readOnly?: boolean; historicalSnapshot?: HistoricalSnapshot }) {
  const fromWorkspace = searchParams.get('from') === 'workspace'
  const workspaceView = searchParams.get('workspaceView')
  const [activeTab, setActiveTab] = useState<TabId>('nodes')
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [locateRequest, setLocateRequest] = useState<{ nodeId: string; requestId: number }>()
  const locateSequence = useRef(0)
  const [analyzingNode, setAnalyzingNode] = useState<NodeExecution | null>(null)
  const [analyzeModalOpen, setAnalyzeModalOpen] = useState(false)
  const [autoHealRun, setAutoHealRun] = useState<FlowRun | null>(null)
  const [approvalCard, setApprovalCard] = useState<ApprovalCardSummary | null>(null)
  const [checkingRetrySource, setCheckingRetrySource] = useState(false)

  const approvalsQuery = useFlowApprovals(flowId ?? '')
  const approvalCards = approvalsQuery.data?.items ?? []
  const pendingApprovals = approvalCards.filter((c) => c.status === 'pending')
  const pendingApprovalNodeIds = useMemo(() => new Set(pendingApprovals.map((c) => c.nodeId)), [pendingApprovals])

  const {
    data: runDetail,
    isLoading: runLoading,
    isError: runError,
    error: runErrorObj,
    refetch: refetchRun,
  } = useFlowRun(flowId ?? '')
  const checkRetrySource = useCallback(async () => {
    setCheckingRetrySource(true)
    try {
      await refetchRun()
    } finally {
      setCheckingRetrySource(false)
    }
  }, [refetchRun])
  const analyzeMutation = useAnalyzeRun()
  const resetAnalysisMutation = useResetAnalysisRun()
  const analysisProgressQuery = useAnalysisProgress(
    flowId ?? '',
    runDetail?.run?.evolution_analysis_status === 'analyzing' || analyzeMutation.isPending,
  )
  const analysisResultQuery = useRunEvolutionAnalysis(flowId ?? '', searchParams.get('analysisId') ?? undefined)
  const refetchAnalysisResult = analysisResultQuery.refetch

  useEffect(() => {
    if (!['completed', 'failed', 'insufficient_evidence'].includes(analysisProgressQuery.data?.status ?? '')) return
    void refetchRun()
    void refetchAnalysisResult()
  }, [analysisProgressQuery.data?.status, refetchAnalysisResult, refetchRun])

  const analyzeDispatchError = analyzeMutation.isError && analyzeMutation.error
    ? analyzeMutation.error instanceof Error ? analyzeMutation.error.message : String(analyzeMutation.error)
    : null

  // Evolution knowledge endpoints (diagnoses/suggestions) authorize by
  // owner-level workflow view permission, while run pages stay reachable via
  // shared-Bot run grants (bot_owner_id='*' rows). Auto-firing those queries
  // for run-visible-only users produced guaranteed 403s; gate them fail-closed
  // on the workflow access probe first.
  const knowledgeWorkflowId = runDetail?.run?.workflow_id ?? ''
  const { data: workflowAccessData, isFetched: workflowAccessFetched } = useWorkflowAccess(knowledgeWorkflowId || null)
  const evolutionKnowledgeEnabled = workflowAccessFetched && (workflowAccessData?.canView ?? false)
  const { data: diagnosesData, isLoading: diagnosesLoading } = useEvolveDiagnoses({
    workflowId: knowledgeWorkflowId,
    limit: 100,
    enabled: !!runDetail?.run?.workflow_id && evolutionKnowledgeEnabled,
  })
  const { data: suggestionsData, isLoading: suggestionsLoading } = useEvolveSuggestions({
    workflowId: knowledgeWorkflowId,
    enabled: !!runDetail?.run?.workflow_id && evolutionKnowledgeEnabled,
  })
  const evolutionKnowledgeDenied = workflowAccessFetched && !evolutionKnowledgeEnabled


  const handleNodeSelect = useCallback((nodeId: string) => {
    setLocateRequest(undefined)
    setSelectedNodeId((prev) => (prev === nodeId ? null : nodeId))
  }, [])

  const handleAnalyze = useCallback((node: NodeExecution) => {
    setAnalyzingNode(node)
  }, [])

  const handleCloseAnalysis = useCallback(() => {
    setAnalyzingNode(null)
  }, [])

  const handleReanalyzeRun = useCallback(() => {
    setAnalyzeModalOpen(true)
  }, [])

  const run = runDetail?.run
  const retrySourceBlocker = runDetail?.retrySourceBlocker
  const nodes = useMemo(() => runDetail?.nodes ?? [], [runDetail?.nodes])
  const workspaceReturnUrl = run?.workflow_id
    ? (() => {
        const params = new URLSearchParams({ workflowId: run.workflow_id })
        if (workspaceView === 'diagnosis') {
          params.set('tab', 'evolution')
          params.set('evoTab', 'diagnosis')
          const analysisId = searchParams.get('analysisId')
          const issueSignature = searchParams.get('issueSignature')
          if (analysisId) params.set('analysisId', analysisId)
          if (issueSignature) params.set('issueSignature', issueSignature)
        }
        return `/workflows/workspace?${params.toString()}`
      })()
    : '/'

  // Compute node progress from actual node_executions data.
  // flow_runs.succeeded_count / failed_count are auto-incremented by the completion
  // callback, but deriving from the nodes array ensures the progress bar always
  // reflects reality even if counts are stale.
  const nodeProgress = useMemo(() => {
    const succeeded = nodes.filter((n) => n.status === 'succeeded').length
    const failed = nodes.filter((n) => n.status === 'failed').length
    const total = Math.max(run?.node_count ?? 0, nodes.length)
    return { succeeded, failed, total }
  }, [nodes, run?.node_count])

  // Keep the main run's existing behavior; child views must never use the mutable spec.
  const workflowQuery = useDbWorkflow(readOnly ? '' : run?.workflow_id ?? '')
  const snapshotError = historicalSnapshot?.flowId !== flowId || !!historicalSnapshot?.isError
  const workflowSpec = readOnly ? undefined : workflowQuery.data
  const specNodes = readOnly ? (snapshotError ? undefined : historicalSnapshot?.nodes) : workflowSpec?.nodes

  const nodeStatusMap = useMemo(() => {
    const map: Record<string, { status: string; executorType?: string; progressMessage?: string | null }> = {}
    for (const n of nodes) {
      map[n.node_id] = {
        status: n.status,
        executorType: n.executor_type,
        progressMessage: n.progress_message,
      }
    }
    return map
  }, [nodes])


  const handleDagNodeSelect = useCallback((nodeId: string) => {
    setSelectedNodeId(nodeId)
    setActiveTab('nodes')
    setLocateRequest({ nodeId, requestId: ++locateSequence.current })
  }, [])
  const missingLocatedNode = locateRequest && !nodes.some(node => node.node_id === locateRequest.nodeId)
    ? locateRequest.nodeId
    : null

  if (runError) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
        <ErrorState
          message={runErrorObj instanceof Error ? runErrorObj.message : 'Failed to load flow run'}
          onRetry={() => void refetchRun()}
        />
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-[1440px] px-5 py-5 lg:px-8">
      {!readOnly && <Link
        to={
          fromWorkspace && run?.workflow_id
            ? workspaceReturnUrl
            : run?.workflow_id
              ? `/workflows/${run.workflow_id}`
              : '/'
        }
        className="mb-4 inline-flex items-center gap-1 text-xs font-medium text-slate-500 transition-colors hover:text-slate-800"
      >
        <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
        </svg>
        {fromWorkspace ? '返回任务护航' : '返回工作流'}
      </Link>}

      {runLoading ? (
        <div className="flex items-center justify-center py-16">
          <div className="h-8 w-8 animate-spin rounded-full border-2 border-gray-300 border-t-blue-600" />
        </div>
      ) : run ? (
        <>
          <RunSummaryHeader
            readOnly={readOnly}
            recoveryExecutionEnabled={recoveryExecutionEnabled}
            retrySourceBlocker={retrySourceBlocker}
            retryDelivery={runDetail?.retryDelivery}
            checkingRetrySource={checkingRetrySource}
            onCheckRetrySource={checkRetrySource}
            run={run}
            nodes={nodes}
            nodeCount={nodeProgress.total}
            succeededCount={nodeProgress.succeeded}
            failedCount={nodeProgress.failed}
            onAutoHeal={(selected) => setAutoHealRun(selected)}
            onApproval={() => setApprovalCard(pendingApprovals[0] ?? approvalCards[0])}
            pendingApprovalCount={pendingApprovals.length}
          />

          <div className="mt-5">
            <RunDagSection
              specNodes={specNodes}
              nodeStatusMap={nodeStatusMap}
              onNodeClick={handleDagNodeSelect}
              selectedNodeId={selectedNodeId ?? undefined}
              readOnly={readOnly}
              snapshotError={snapshotError}
              definitionError={workflowQuery.isError}
              onRetryDefinition={() => void workflowQuery.refetch()}
            />
          </div>

          {!readOnly && <div className="mt-4">
            <InterventionPanel
              flowId={flowId ?? ''}
              runStatus={run.status}
              nodes={nodes}
              suppressRetry={runDetail?.retryDelivery !== undefined || retrySourceBlocker !== undefined || checkingRetrySource}
            />
          </div>}

          <div className="mt-4">
            <ApprovalPanel flowId={flowId ?? ''} readOnly={readOnly} />
          </div>

          <div className="mt-4">
            <EvolutionAnalysisPanel
              readOnly={readOnly}
              workflowId={run.workflow_id ?? ''}
              flowId={flowId ?? ''}
              run={run}
              diagnoses={diagnosesData?.diagnoses ?? []}
              suggestions={suggestionsData?.suggestions ?? []}
              diagnosesLoading={diagnosesLoading}
              suggestionsLoading={suggestionsLoading}
              knowledgeAccessDenied={evolutionKnowledgeDenied}
              onReanalyze={handleReanalyzeRun}
              onReset={() => resetAnalysisMutation.mutate(run.flow_id)}
              resetting={resetAnalysisMutation.isPending}
              analyzing={run.evolution_analysis_status === 'analyzing' || analyzeMutation.isPending}
              progress={analysisProgressQuery.data?.progress ?? null}
              progressError={analysisProgressQuery.isError}
              dispatchError={analyzeDispatchError}
              analysis={analysisResultQuery.data?.analysis ?? null}
              analysisLoading={analysisResultQuery.isLoading}
              analysisError={analysisResultQuery.isError ? analysisResultQuery.error : null}
              onRetryAnalysisResult={() => void analysisResultQuery.refetch()}
            />
          </div>

          {!readOnly && run && (
            <AnalyzeRunBotModal
              flowId={run.flow_id}
              workflowId={run.workflow_id}
              originBotId={run.origin_bot_id ? String(run.origin_bot_id).split(":")[0].trim() : null}
              analyzeMutation={analyzeMutation}
              isOpen={analyzeModalOpen}
              onClose={() => setAnalyzeModalOpen(false)}
            />
          )}
          {!readOnly && autoHealRun && (
            <AutoHealPanel
              run={autoHealRun}
              onClose={() => setAutoHealRun(null)}
              onRerunComplete={() => void refetchRun()}
            />
          )}
          {!readOnly && approvalCard && run && (
            <ApprovalSlidePanel
              card={approvalCard}
              run={run}
              onClose={() => setApprovalCard(null)}
              onResolved={() => void approvalsQuery.refetch()}
            />
          )}
          <div className="mt-6 flex flex-wrap items-center justify-between gap-x-6 border-b border-border">
            <nav className="-mb-px flex gap-6" aria-label="运行详情视图">
              <TabButton active={activeTab === 'nodes'} onClick={() => { setLocateRequest(undefined); setActiveTab('nodes') }} label="节点" />
              <TabButton active={activeTab === 'dingtalk'} onClick={() => { setLocateRequest(undefined); setActiveTab('dingtalk') }} label="钉钉通知" />
              <TabButton active={activeTab === 'archive'} onClick={() => { setLocateRequest(undefined); setActiveTab('archive') }} label="运行档案" />
              <TabButton active={activeTab === 'compression'} onClick={() => { setLocateRequest(undefined); setActiveTab('compression') }} label="上下文压缩" />
            </nav>
            <p className="py-2 text-[11px] text-muted-foreground">日志统一至「运行档案 → 运行过程 → 运行日志」</p>
          </div>

          <div className="mt-4">
            {activeTab === 'nodes' && (
              <div className="space-y-4">
                {missingLocatedNode && <p role="status" className="rounded-lg border border-border bg-muted/40 px-4 py-3 text-sm text-muted-foreground [overflow-wrap:anywhere]">
                  节点「{missingLocatedNode}」尚无执行记录；不会推断输入、输出或执行结果。
                </p>}
                <SubworkflowProvider flowId={flowId}>
                <NodeExecutionList
                  readOnly={readOnly}
                  flowId={flowId}
                  subworkflowGroups={(run as FlowRun & { subworkflowGroups?: SubworkflowGroupRef[] }).subworkflowGroups}
                  nodes={nodes}
                  onSelectNode={handleNodeSelect}
                  selectedNodeId={selectedNodeId ?? undefined}
                  locateRequest={locateRequest}
                  workflowSpec={workflowSpec}
                  onAnalyze={handleAnalyze}
                  onApproval={(node) => {
                    const card = pendingApprovals.find((c) => c.nodeId === node.node_id)
                    if (card) setApprovalCard(card)
                  }}
                  approvalNodeIds={pendingApprovalNodeIds}
                  renderSubworkflowLinks={(node) => <SubworkflowLinks
                    nodeId={node.node_id} ancestors={ancestors}
                    renderRun={(childFlowId) => <ChildRunDetailContent key={childFlowId} flowId={childFlowId} searchParams={new URLSearchParams()} ancestors={[...ancestors, childFlowId]} />}
                  />}
                />
                <UnattributedSubworkflowLinks
                  nodeIds={nodes.filter(node => node.executor_type === 'subworkflow').map(node => node.node_id)}
                  ancestors={ancestors}
                  renderRun={(childFlowId) => <ChildRunDetailContent key={childFlowId} flowId={childFlowId} searchParams={new URLSearchParams()} ancestors={[...ancestors, childFlowId]} />}
                />
                </SubworkflowProvider>
              </div>
            )}

            {activeTab === 'dingtalk' && (
              <DingTalkNotificationPanel flowId={flowId} readOnly={readOnly} nodeExecutions={nodes} />
            )}

            {activeTab === 'archive' && (
              <RunArchivePanel flowId={flowId ?? ''} runStatus={run?.status} />
            )}

            {activeTab === 'compression' && (
              <CompressionPanel flowId={flowId ?? ''} />
            )}


          </div>
        </>
      ) : (
        <ErrorState
          title="未找到运行记录"
          message={`未找到ID为: ${flowId}`}
        />
      )}
      {!readOnly && analyzingNode && (
        <AnalysisModal node={analyzingNode} onClose={handleCloseAnalysis} />
      )}
    </div>
  )
}


function EvolutionAnalysisPanel({
  readOnly,
  flowId,
  workflowId,
  run,
  diagnoses,
  suggestions,
  diagnosesLoading,
  suggestionsLoading,
  knowledgeAccessDenied,
  onReanalyze,
  onReset,
  analyzing,
  progress,
  progressError,
  resetting,
  dispatchError,
  analysis,
  analysisLoading,
  analysisError,
  onRetryAnalysisResult,
}: {
  readOnly: boolean
  flowId: string
  workflowId: string
  run: Parameters<typeof RunSummaryHeader>[0]['run']
  diagnoses: { diagnosis_id: string; flow_id?: string | null; failure_signature?: string | null; failure_mode?: string | null; error_text?: string | null; reasoning?: string | null }[]
  suggestions: { id: string; evidenceRuns?: string[]; weakNode?: string; kind?: string; description?: string; status?: string }[]
  diagnosesLoading: boolean
  suggestionsLoading: boolean
  knowledgeAccessDenied?: boolean
  onReanalyze: () => void
  onReset: () => void
  analyzing: boolean
  progress: WorkflowAnalysisProgressResponse['progress']
  progressError: boolean
  resetting: boolean
  dispatchError?: string | null
  analysis: RunEvolutionAnalysisResponse | null
  analysisLoading: boolean
  analysisError: unknown
  onRetryAnalysisResult: () => void
}) {
  const flowDiagnoses = diagnoses.filter((d) => d.flow_id === flowId)
  const flowSuggestions = suggestions.filter((s) => !s.evidenceRuns || s.evidenceRuns.includes(flowId))
  const hasAnalyzed = run.evolution_analysis_status === 'completed' || run.evolution_analysis_status === 'failed'
  const evolutionUrl = (diagnosis?: RunEvolutionAnalysisResponse['diagnoses'][number]) => {
    const params = new URLSearchParams({ workflowId, tab: 'evolution', evoTab: 'diagnosis', runId: flowId })
    if (analysis?.analysisId) params.set('analysisId', analysis.analysisId)
    if (diagnosis?.failureSignature) params.set('issueSignature', diagnosis.failureSignature)
    return `/workflows/workspace?${params.toString()}`
  }

  return (
    <section className="min-w-0 rounded-2xl border border-border bg-card px-5 py-4 shadow-sm" aria-label="进化分析">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-medium text-slate-900">进化分析</h3>
          <AnalysisStatusBadge status={run.evolution_analysis_status} />
          {run.evolution_analyzed_at && Number(run.evolution_analyzed_at) > 0 && (
            <span className="text-[11px] text-slate-400">
              {new Date(Number(run.evolution_analyzed_at) * 1000).toLocaleString()}
            </span>
          )}</div>
          {!diagnosesLoading && !suggestionsLoading && !analyzing && (
            <p className="mt-1.5 text-xs text-slate-500">
              {knowledgeAccessDenied
                ? '当前账号对该工作流的诊断与建议数据无查看权限'
                : flowDiagnoses.length > 0 || flowSuggestions.length > 0
                  ? `${flowDiagnoses.length} 条诊断 · ${flowSuggestions.length} 条建议`
                  : '当前运行暂无诊断或建议'}
            </p>
          )}
        </div>
        <div className="flex max-w-full flex-wrap items-center gap-2">
          {!readOnly && analyzing && (
            <button
              type="button"
              onClick={onReset}
              disabled={resetting}
              className="px-2 py-1.5 text-xs font-medium text-slate-500 hover:text-slate-800 disabled:opacity-60"
            >
              {resetting ? '取消中...' : '取消分析'}
            </button>
          )}
          {!readOnly && <button
            type="button"
            onClick={onReanalyze}
            disabled={analyzing}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium disabled:opacity-60 ${flowSuggestions.length > 0 ? 'border border-border bg-card text-muted-foreground hover:bg-muted' : 'bg-primary text-primary-foreground hover:bg-primary/90'}`}
          >
            {analyzing ? '分析中...' : hasAnalyzed ? '重新分析' : '分析'}
          </button>}
          {(run as FlowRun & { evolution_analysis_error?: string | null }).evolution_analysis_error && !analyzing && (
            <span className="max-w-[260px] truncate text-[10px] text-red-600" title={String((run as FlowRun & { evolution_analysis_error?: string | null }).evolution_analysis_error)}>
              {String((run as FlowRun & { evolution_analysis_error?: string | null }).evolution_analysis_error)}
            </span>
          )}
          {!readOnly && flowSuggestions.length > 0 && !analysis && (
            <Link
              to={evolutionUrl()}
              className="rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90"
            >
              查看建议
            </Link>
          )}
        </div>
      </div>

      {(diagnosesLoading || suggestionsLoading) && (
        <p className="mt-3 text-xs text-gray-500">加载诊断与建议...</p>
      )}

      {analyzing && (
        <div
          className="mt-3 rounded-lg border border-blue-100 bg-blue-50/60 px-3 py-2.5"
          role="status"
          aria-live="polite"
        >
          <div className="flex flex-wrap items-center gap-2 text-xs text-blue-700">
            <span className="inline-block h-3 w-3 shrink-0 animate-spin rounded-full border border-current border-t-transparent" />
            <span className="font-medium">{progress?.message ?? '正在等待 Bot 上报进度'}</span>
            {progress && (
              <span className="text-[11px] tabular-nums text-slate-400">
                已用时 {formatAnalysisElapsed(progress.elapsedMs)}
              </span>
            )}
          </div>
          {progress?.inputSummary && (
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
              <span>{`结构化事件 ${progress.inputSummary.evidenceIncluded}/${progress.inputSummary.evidenceTotal}${progress.inputSummary.evidenceStatus === 'complete' ? '' : '（不完整）'}· 节点 ${progress.inputSummary.nodeCount}（失败 ${progress.inputSummary.failedNodeCount}）· Trace ${progress.inputSummary.traceCount}`}</span>
              {progress.inputSummary.truncated && (
                <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-600">输入已截断</span>
              )}
            </div>
          )}
          {!progress && progressError && (
            <p className="mt-1.5 text-[11px] text-slate-500">进度暂不可用，分析仍在后台运行</p>
          )}
        </div>
      )}

      {dispatchError && (
        <p className="mt-3 text-xs text-red-600">分析任务派发失败：{dispatchError}</p>
      )}

      {!analyzing && analysisLoading && (
        <p className="mt-3 text-xs text-slate-500">加载本次分析结果...</p>
      )}

      {!analyzing && analysisError && (
        <div className="mt-3 flex items-center justify-between gap-3 rounded-lg border border-red-100 bg-red-50 px-3 py-2 text-xs text-red-700">
          <span>分析结果加载失败：{analysisError instanceof Error ? analysisError.message : String(analysisError)}</span>
          <button type="button" onClick={onRetryAnalysisResult} className="shrink-0 font-medium hover:text-red-900">重试</button>
        </div>
      )}

      {!analyzing && analysis?.status === 'completed' && (
        <div className="mt-3">
          <AggregationProgress workflowId={workflowId} flowId={flowId} readOnly={readOnly} />
          <RunEvolutionAnalysis
            analysis={analysis}
            renderOptimizeLink={(diagnosis) => !readOnly && diagnosis.proposal ? (
              <Link
                to={evolutionUrl(diagnosis)}
                className="shrink-0 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90"
              >
                查看建议
              </Link>
            ) : null}
          />
        </div>
      )}

      {!analyzing && !analysisLoading && !analysis && !analysisError && !diagnosesLoading && !suggestionsLoading && flowDiagnoses.length === 0 && flowSuggestions.length === 0 && (
        <p className="mt-3 text-xs text-slate-500">{readOnly ? '暂无分析结果。' : '点击“分析”开始诊断。'}</p>
      )}
    </section>
  )
}

function TabButton({ active, onClick, label }: { active: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      aria-current={active ? 'page' : undefined}
      onClick={onClick}
      className={`rounded-t-sm border-b-2 px-1 py-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
        active
          ? 'border-primary text-primary'
          : 'border-transparent text-muted-foreground hover:border-border hover:text-foreground'
      }`}
    >
      {label}
    </button>
  )
}
