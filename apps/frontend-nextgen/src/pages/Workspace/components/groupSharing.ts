import type { GroupView } from '@/domain/collaboration';

export function getGroupShareDisabledReason(group: GroupView | null, actorId: string | undefined): string | undefined {
  // 群列表只带轻量成员摘要；加载详情后以完整成员名单为准。
  const members = group?.participantDetailsLoaded ? group.participants : group?.participantSummaries ?? group?.participants;
  return actorId && members?.some((member) => member.actorId === actorId)
    ? undefined
    : '当前角色不是协作群成员';
}
