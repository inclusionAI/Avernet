import { Avatar } from '@/components/ui';
import type { IdentityView } from '@/domain/collaboration';
import { isSameHumanIdentity } from '@/domain/userIdentity';
import { buildMessageBlocks } from '@/services/workspace/messageBlockBuilder';
import type { ConversationTarget } from '@/services/workspace/workspaceModel';
import { formatChatTime } from '@/utils/format';
import type { ChatMessage } from '@tc-chat/core';
import type { ReactNode } from 'react';

export function getMessageTime(message: ChatMessage) {
  const displayTime = message.extra?.displayTime;
  if (displayTime) return formatChatTime(displayTime);
  return formatChatTime(message.createdAt);
}

export function getMessageBlocks(message: ChatMessage) {
  return buildMessageBlocks(message);
}

// dmore 交付包复测（index.html + artboard-005/006/009/013 一致，2026-10-10）：消息区
// 用户与 Bot 头像均为 24px 圆、距内容列 12px（x=36）；旧 32px/无头像系早期误读。
function renderUserAvatar(name: string, avatarUrl?: string) {
  return <Avatar name={name} src={avatarUrl} size={24} />;
}

function renderBotAvatar(name: string, avatar?: string) {
  return <Avatar name={name} src={avatar} size={24} />;
}

export function resolveSingleSender(
  message: ChatMessage,
  target: ConversationTarget,
  viewer?: IdentityView | null,
  userAvatarUrl?: string,
  authenticatedUserId?: string | null,
  authenticatedUserName?: string | null,
): { name: string; avatar: ReactNode | null } {
  if (message.role === 'assistant') {
    const name = target.name || '未命名 Bot';
    return { name, avatar: renderBotAvatar(name, target.avatar) };
  }
  const senderId = typeof message.extra?.senderId === 'string' ? message.extra.senderId : undefined;
  const senderName = typeof message.extra?.senderName === 'string' ? message.extra.senderName.trim() : '';
  // 消息自带的发送人快照永远优先：同一条历史消息换人查看、发送人改名后都应
  // 保留创建时名称。快照缺失时只允许对「当前查看者自己的消息」用当前身份降级；
  // 其他发送人的消息回退到稳定 senderId，绝不借用当前登录人的名字。
  // Boundary note: only a message without any sender marker is treated as the
  // 1:1 chat's own message. Multi-party history always carries senderId and/or
  // senderName, so the viewer's name (and avatar) is never borrowed for it.
  const isCurrentUser = senderId
    ? isSameHumanIdentity(senderId, authenticatedUserId, 'human')
    : !senderName;
  const currentUserName =
    authenticatedUserName?.trim() ||
    (viewer?.kind === 'user' ? viewer.displayName : '') ||
    '';
  const name =
    senderName || (isCurrentUser ? currentUserName : '') || senderId || '未命名成员';
  // The viewer avatar belongs to the current user only. When the authenticated
  // id is available we require a real match; this panel is single-chat, so an
  // unknown id still falls back to "user messages are mine". Another sender's
  // message must render its own initials rather than impersonate the viewer.
  const avatarBelongsToCurrentUser = senderId
    ? !authenticatedUserId || isSameHumanIdentity(senderId, authenticatedUserId, 'human')
    : !senderName;
  const currentUserAvatar = avatarBelongsToCurrentUser
    ? userAvatarUrl ?? (viewer?.kind === 'user' ? viewer.avatarUrl : undefined)
    : undefined;
  return { name, avatar: renderUserAvatar(name, currentUserAvatar) };
}
