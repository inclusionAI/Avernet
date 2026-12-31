import { getProjectedWorkflowRun, type WorkflowRunReference } from '@/domain/workflowRunCard';
import type { Block } from '@tc-chat/core';
import { createContext, useContext, type ReactNode } from 'react';
import { WorkflowRunCard } from './index';

type CardContext = {
  ready?: boolean;
  authenticatedUserId?: string | null;
  conversationKey: string;
  onOpenWorkflowRun?: (reference: WorkflowRunReference) => void;
};
const Context = createContext<CardContext>({ conversationKey: '' });
export function WorkflowRunMessageScope({ children, ...value }: CardContext & { children: ReactNode }) {
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
function WorkflowRunBlock({ block }: { block: Block }) {
  const context = useContext(Context);
  const reference = getProjectedWorkflowRun(block);
  return reference ? <WorkflowRunCard reference={reference} {...context} /> : null;
}
/** Stable renderer identity: replacing an open-details callback must not remount or re-read a card. */
export const workflowRunRenderers = { 'workflow-run-card': WorkflowRunBlock };
