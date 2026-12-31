import WorkflowBindingPanel from '@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowBindingPanel';
import type { BotServiceMode } from '@/domain/botWorkshop';
import type { WorkflowBindingPermission, WorkflowBindingReleaseLabel } from '@/domain/taskEscortWorkflowBinding';
import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import { render } from '@testing-library/react';

export const request = jest.mocked(backendRequest);
export const workflows = [
  { workflowId: 'risk/a', title: '风险处理器', packId: null, updatedAt: 1 },
  { workflowId: 'orders', title: '订单审核', packId: null, updatedAt: 2 },
];
export const botId = 'bot-1';
export const botOwnerId = 'owner-1';
export const priorRevision = '90071992547409933';
export const nextRevision = '90071992547409934';
export const allowed: Omit<WorkflowBindingPermission, 'workflowId'> = {
  canManageBinding: true,
  botType: 'personal',
  id: 4,
  botId,
  botOwnerId,
  bindingEnabled: 1,
  versionMode: 'follow',
  primaryReleaseId: null,
  bindingRevision: priorRevision,
};
export const risk = '/api/workflows/risk%2Fa/binding-management';
export const riskPermissions = `${risk}/permissions`;
export const riskConfig = `${riskPermissions}/${allowed.id}/version-config`;
export const releases = [
  { releaseId: '90071992547409931', version: 8, deployNumber: 29, tagName: 'stable', isActive: false },
  { releaseId: '101', version: 8, deployNumber: 15, tagName: null, isActive: false },
];
const active = { version: 3, deployNumber: 33, tagName: 'rollback' };
export const published = [releases[0], { ...releases[1], isActive: true }];

export function stubApi({
  orderStatus,
  saveStatus,
  botType = 'personal',
  canManageBinding = true,
  neverConfigured = false,
  lockedReleaseId,
  pendingReleaseId,
  lockUnavailable,
  bindingEnabled = 1,
  releaseOptions = releases,
  defaultRelease = active,
  releaseGate,
  releaseStatus,
}: {
  orderStatus?: number;
  saveStatus?: number;
  botType?: WorkflowBindingPermission['botType'];
  canManageBinding?: boolean;
  neverConfigured?: boolean;
  lockedReleaseId?: string;
  pendingReleaseId?: string | null;
  lockUnavailable?: boolean;
  bindingEnabled?: 0 | 1;
  releaseOptions?: typeof releases;
  defaultRelease?: WorkflowBindingReleaseLabel | null;
  releaseGate?: Promise<void>;
  releaseStatus?: number;
} = {}) {
  const grant = { ...allowed, botType, canManageBinding };
  let current: typeof allowed = neverConfigured
    ? { ...grant, bindingEnabled: null, versionMode: null, bindingRevision: null }
    : lockedReleaseId
    ? {
        ...grant,
        bindingEnabled,
        versionMode: 'lock',
        primaryReleaseId: lockedReleaseId,
        pendingReleaseId,
        lockUnavailable,
      }
    : grant;
  request.mockImplementation(async (url, options) => {
    if (url === riskConfig && options?.method === 'PUT') {
      if (saveStatus) throw new BackendRequestError('upstream failure', { status: saveStatus, apiPath: url });
      const { expectedRevision, ...config } = options.data as Partial<typeof current> & {
        expectedRevision: string | null;
      };
      if (expectedRevision !== current.bindingRevision) {
        throw new BackendRequestError('stale revision', { status: 409, apiPath: url });
      }
      // Service lock changes and cancellations keep the online ID and revision until confirmed traffic cutover.
      if (
        current.botType === 'service' &&
        current.versionMode === 'lock' &&
        config.bindingEnabled === current.bindingEnabled
      ) {
        current = {
          ...current,
          pendingReleaseId: config.primaryReleaseId === current.primaryReleaseId ? null : config.primaryReleaseId,
        };
        return { ok: true, permissionId: current.id, ...current };
      }
      current = {
        ...current,
        ...config,
        lockUnavailable: undefined,
        bindingRevision: String(BigInt(current.bindingRevision ?? '0') + BigInt(1)),
      };
      return { ok: true, permissionId: current.id, ...current };
    }
    if (options?.method !== 'GET') throw new Error(`Unexpected write: ${url}`);
    if (url === riskPermissions) return [current];
    if (url === '/api/workflows/orders/binding-management/permissions') {
      if (orderStatus) throw new BackendRequestError('order read failed', { status: orderStatus, apiPath: url });
      return [];
    }
    if (url === `${risk}/releases`) {
      if (releaseGate) await releaseGate;
      if (releaseStatus)
        throw new BackendRequestError('release lookup failed', { status: releaseStatus, apiPath: url });
      return { workflowId: 'risk/a', versions: releaseOptions, active: defaultRelease };
    }
    throw new Error(`Unexpected request ${url}`);
  });
  return {
    lockElsewhere: (releaseId: string) => {
      current = { ...current, versionMode: 'lock', primaryReleaseId: releaseId, bindingRevision: nextRevision };
    },
  };
}

export function renderPanel(
  onSelectWorkflow = jest.fn(),
  serviceMode: BotServiceMode = 'non-service',
  editable = true,
) {
  return render(
    <WorkflowBindingPanel
      workflows={workflows}
      selectedWorkflowId={null}
      botId={botId}
      botOwnerId={botOwnerId}
      serviceMode={serviceMode}
      editable={editable}
      onSelectWorkflow={onSelectWorkflow}
    />,
  );
}

export const writes = () => request.mock.calls.filter(([, options]) => options?.method !== 'GET');

export function resetBindingApi() {
  request.mockReset();
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
}
