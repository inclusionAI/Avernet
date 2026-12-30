import { Button } from '@/components/ui/Button';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { preflightBotManagement } from '@/services/workspace/botManagementPreflight';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import { history } from '@umijs/max';
import { useCallback, useEffect, useRef, useState } from 'react';

export function useBotManagementNavigation(userId: string | null) {
  const [message, setMessage] = useState<string>();
  const active = useRef({ userId, pending: false });
  // Fence old-user and unmounted requests, and allow only one navigation at a time.
  useEffect(() => {
    const request = { userId, pending: false };
    active.current = request;
    setMessage(undefined);
    return () => { active.current = { userId: null, pending: false }; };
  }, [userId]);
  const openBotManagement = useCallback(async (bot: ChatBotView) => {
    const request = active.current;
    if (!userId || request.userId !== userId || request.pending) return;
    request.pending = true;
    try {
      const result = await preflightBotManagement(bot);
      if (active.current !== request) return;
      if (result.message !== undefined) {
        setMessage(result.message);
        return;
      }
      useSpaceContextStore.getState().setCurrentSpaceId(result.spaceId);
      history.push(`/bot-workshop?keyword=${encodeURIComponent(bot.displayName)}`);
    } catch {
      if (active.current === request) setMessage('暂时无法确认空间访问权限，请稍后重试。');
    } finally {
      request.pending = false;
    }
  }, [userId]);
  const managementNotice = (
    <Modal open={message !== undefined} onOpenChange={(open) => { if (!open) setMessage(undefined); }}>
      <ModalContent size="lg">
        <ModalHeader>
          <ModalTitle className="text-lg">暂时无法进入 Bot 管理</ModalTitle>
          <ModalDescription className="whitespace-pre-line text-sm leading-relaxed">{message}</ModalDescription>
        </ModalHeader>
        <ModalFooter><Button onClick={() => setMessage(undefined)}>我知道了</Button></ModalFooter>
      </ModalContent>
    </Modal>
  );
  return { openBotManagement, managementNotice };
}
