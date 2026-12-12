import { parseWorkflowWaitCard, type WorkflowWaitCardData } from '@/domain/workflowWaitCards';
import type { PanelContentProps } from '@tc-chat/ui/es/SidePanelContent';
import { ApprovalWorkflowCard } from './ApprovalWorkflowCard';
import { HumanWorkflowCard } from './HumanWorkflowCard';
import { WorkflowCardError } from './WorkflowCardFrame';

/** Local AixUI entry: consume only the explicitly versioned params.content contract. */
export function WorkflowWaitCard({ params }: PanelContentProps) {
  let card: WorkflowWaitCardData;
  try {
    card = parseWorkflowWaitCard(params.content);
  } catch {
    return <WorkflowCardError message="工作流卡片数据无效，请使用卡片下方的原始提示或命令。" />;
  }
  const identity =
    card.kind === 'approval'
      ? [card.kind, card.flowId, card.nodeId, card.approvalCardId]
      : [card.kind, card.flowId, card.nodeId, card.sessionKey, card.waitId];
  return card.kind === 'approval' ? (
    <ApprovalWorkflowCard key={JSON.stringify(identity)} card={card} />
  ) : (
    <HumanWorkflowCard key={JSON.stringify(identity)} card={card} />
  );
}
