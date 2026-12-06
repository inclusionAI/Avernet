import type { PageId, ViewProps } from '@/domain/taskEscortWorkspace';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import type { ComponentType } from 'react';
import { lazy } from 'react';
import { Dashboard } from './Dashboard';

const ApprovalWorkbench = lazy(() =>
  import('./ApprovalWorkbench').then((module) => ({ default: module.ApprovalWorkbench })),
);

function GlobalApprovalWorkbench() {
  const scope = useTaskEscortWorkspaceScope();
  return <ApprovalWorkbench scope={scope} />;
}

export const views: Record<PageId, ComponentType<ViewProps>> = {
  dashboard: Dashboard,
  workbench: GlobalApprovalWorkbench,
  runs: lazy(() => import('./Runs').then((module) => ({ default: module.Runs }))),
  issues: lazy(() => import('./Issues').then((module) => ({ default: module.Issues }))),
  experiences: lazy(() => import('./Experiences').then((module) => ({ default: module.Experiences }))),
  editor: lazy(() => import('./Editor').then((module) => ({ default: module.Editor }))),
  settings: lazy(() => import('./Settings').then((module) => ({ default: module.Settings }))),
};
