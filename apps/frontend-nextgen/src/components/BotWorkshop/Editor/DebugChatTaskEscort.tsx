import { TaskEscortPanel } from '@/components/Workspace/TaskEscortPanel';
import { TaskEscortTrigger } from '@/components/Workspace/TaskEscortPanel/TaskEscortTrigger';
import { useTaskEscortPanelNavigation } from '@/components/Workspace/TaskEscortPanel/useTaskEscortPanelNavigation';
import { useState } from 'react';

interface DebugChatTaskEscortProps {
  scopeKey: string;
  botName: string;
}

function ScopedDebugChatTaskEscort({ scopeKey, botName }: DebugChatTaskEscortProps) {
  const [open, setOpen] = useState(false);
  const navigation = useTaskEscortPanelNavigation(scopeKey);
  const requestClose = () => navigation.requestClose(() => setOpen(false));

  return (
    <>
      <TaskEscortTrigger open={open} onClick={() => (open ? requestClose() : setOpen(true))} />
      <TaskEscortPanel open={open} history={navigation.history} onClose={requestClose} botName={botName} />
    </>
  );
}

export function DebugChatTaskEscort({ scopeKey, botName }: DebugChatTaskEscortProps) {
  // 身份或调试上下文切换时同步重建开态与导航，旧回调只属于已卸载的实例。
  return <ScopedDebugChatTaskEscort key={scopeKey} scopeKey={scopeKey} botName={botName} />;
}
