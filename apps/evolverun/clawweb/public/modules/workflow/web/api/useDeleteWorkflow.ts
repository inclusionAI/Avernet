import { useMutation, useQueryClient } from '@tanstack/react-query'
import { fetchJson } from '@avernet/clawweb-shared/web/api/client'

export function useDeleteWorkflow() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (workflowId: string) => {
      const receipt = await fetchJson<{ ok: boolean; workflowId: string }>(
        `/api/workflows/${encodeURIComponent(workflowId)}?retainPack=true`,
        { method: 'DELETE', headers: { 'X-Pack-Version-CSRF': '1' } },
      )
      if (receipt?.ok !== true || receipt.workflowId !== workflowId) throw new Error('工作流删除回执无效')
      return receipt
    },
    retry: false,
    onSuccess: (_data, workflowId) => {
      // Remove draft-specific data rather than refetching a workflow that no longer exists.
      for (const key of ['db-workflow', 'editor-workflow-document', 'workflow-history', 'workflow-access', 'workflow-clone-preview']) {
        queryClient.removeQueries({ queryKey: [key, workflowId] })
      }
      for (const key of ['workflow-types', 'db-workflows', 'workflows-page', 'workflow-clone-candidates', 'facade-bindings', 'facades-page']) {
        void queryClient.invalidateQueries({ queryKey: [key] })
      }
    },
  })
}

export function deleteWorkflowErrorMessage(error: unknown): string {
  const failure = error as { status?: number; body?: string } | null
  if (failure?.status === 409) {
    try {
      const code = JSON.parse(failure.body ?? '{}')?.code
      if (code === 'WORKFLOW_RETIREMENT_REQUIRED') return '工作流已部署或不符合草稿删除条件，不能直接删除。请联系管理员处理下线。'
      if (code === 'LEGACY_PACK_OPERATION_UNRESOLVED') return '有未完成的旧版 Pack 操作，请联系管理员核对后再删除。'
    } catch { /* A non-JSON conflict still blocks deletion. */ }
    return '工作流状态冲突，无法删除。请刷新后核对。'
  }
  if (failure?.status === 401 || failure?.status === 403) return '请确认登录状态和工作流编辑权限。'
  return '未能确认删除结果，请刷新工作流列表核对。'
}
