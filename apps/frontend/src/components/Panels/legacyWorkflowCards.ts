import { getPanelContent, registerPanelContent } from '@aix-chat/ui';

const legacyWorkflowCardKeys = [
  'workflowWait.WaitCard',
  'workflow.WorkflowRunCard',
] as const;

// 旧版仅隐藏不支持的卡片，完整提示文本和命令仍由聊天 SDK 正常渲染。
function LegacyWorkflowCardFallback(): null {
  return null;
}

export function registerLegacyWorkflowCardFallbacks(): void {
  for (const key of legacyWorkflowCardKeys) {
    if (!getPanelContent(key)) {
      registerPanelContent(key, LegacyWorkflowCardFallback);
    }
  }
}
