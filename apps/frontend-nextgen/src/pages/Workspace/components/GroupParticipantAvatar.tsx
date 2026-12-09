import { Avatar } from '@/components/ui';
import { BotDisplayAvatar } from '@/components/Workspace/BotDisplayAvatar';
import type { ParticipantSummaryView } from '@/domain/collaboration';
import { imageAvatarSource } from '@/utils/avatarSource';

/** 群列表、聊天顶栏与会话空态共用成员头像和回退规则。 */
export function GroupParticipantAvatar({ participant, size }: { participant: ParticipantSummaryView; size: number }) {
  const { actorId, kind, name, avatarUrl } = participant;
  return kind === 'bot' ? (
    <BotDisplayAvatar botId={actorId} name={name} avatarUrl={avatarUrl} size={size} />
  ) : (
    <Avatar name={name} src={imageAvatarSource(avatarUrl)} size={size} />
  );
}
