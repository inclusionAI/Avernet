import type { PageId, ViewProps } from '@/domain/taskEscortWorkspace';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import type { ComponentType } from 'react';
import { lazy } from 'react';
import { Dashboard } from './Dashboard';

const WorkspaceViews = lazy(() =>
  import('./parity/WorkspaceViews').then((module) => ({ default: module.WorkspaceViews })),
);

function WorkflowApprovalWorkbench() {
  const scope = useTaskEscortWorkspaceScope();
  const { context, workflows } = useTaskEscortWorkspaceContext(scope);
  return <WorkspaceViews page="workbench" context={context} workflows={workflows} />;
}

export const views: Record<PageId, ComponentType<ViewProps>> = {
  dashboard: Dashboard,
  workbench: WorkflowApprovalWorkbench,
  runs: lazy(() => import('./Runs').then((module) => ({ default: module.Runs }))),
  issues: lazy(() => import('./Issues').then((module) => ({ default: module.Issues }))),
  experiences: lazy(() => import('./Experiences').then((module) => ({ default: module.Experiences }))),
  editor: lazy(() => import('./Editor').then((module) => ({ default: module.Editor }))),
  settings: lazy(() => import('./Settings').then((module) => ({ default: module.Settings }))),
};
