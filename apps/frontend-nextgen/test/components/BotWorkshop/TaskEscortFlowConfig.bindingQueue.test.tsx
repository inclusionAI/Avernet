/** @jest-environment jsdom */

import WorkflowBindingPanel from '@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowBindingPanel';
import { backendRequest } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

const request = jest.mocked(backendRequest);
const target = { botId: 'bot', botOwnerId: 'owner' };
const workflows = Array.from({ length: 7 }, (_, i) => ({
  workflowId: `wf-${i}`,
  title: `流程 ${i}`,
  packId: null,
  updatedAt: 0,
}));
const row = {
  ...target,
  id: 1,
  bindingEnabled: 1,
  versionMode: 'follow',
  primaryReleaseId: null,
  bindingRevision: '1',
};
const route = (i: number, leaf: string) => `/api/workflows/wf-${i}/binding-management/${leaf}`;
const permissions = (i: number) => route(i, 'permissions');
const releases = (i: number) => route(i, 'releases');
const urls = () => request.mock.calls.map(([url]) => url);

function holdRequests() {
  const pending = new Map<string, (value: unknown) => void>();
  let peak = 0;
  request.mockImplementation(
    (url) =>
      new Promise((resolve) => {
        if (pending.has(url)) throw new Error(`Duplicate in-flight request: ${url}`);
        pending.set(url, resolve);
        peak = Math.max(peak, pending.size);
      }),
  );
  async function finish(url: string, value: unknown) {
    const resolve = pending.get(url);
    if (!resolve) throw new Error(`Not in flight: ${url}`);
    pending.delete(url);
    await act(async () => resolve(value));
  }
  return { pending, finish, peak: () => peak };
}

const props = { ...target, workflows, selectedWorkflowId: null, onSelectWorkflow: jest.fn() };
beforeEach(() => {
  request.mockReset();
  props.onSelectWorkflow.mockClear();
});

test('shares three slots across all cards, prioritizes permissions, and still fills every version summary', async () => {
  const network = holdRequests();
  render(<WorkflowBindingPanel {...props} />);
  expect(urls()).toEqual([0, 1, 2].map(permissions));
  fireEvent.click(screen.getByRole('button', { name: '查看流程：流程 6' }));
  expect(props.onSelectWorkflow).toHaveBeenCalledWith('wf-6');
  // Out-of-order completion frees exactly one slot, not another batch.
  await network.finish(permissions(1), [row]);
  expect(urls()).toEqual([0, 1, 2, 3].map(permissions));
  for (const i of [0, 2, 3, 4, 5, 6]) await network.finish(permissions(i), [row]);
  for (const i of [1, 0, 2, 3, 4, 5, 6]) {
    await network.finish(releases(i), {
      workflowId: `wf-${i}`,
      versions: [],
      active: { version: 1, deployNumber: 9, tagName: null },
    });
  }
  expect(network.peak()).toBe(3);
  expect(urls()).toEqual([...workflows.map((_, i) => permissions(i)), ...[1, 0, 2, 3, 4, 5, 6].map(releases)]);
  expect(screen.getAllByText('跟随默认运行版本 · V1 #9')).toHaveLength(7);
});

test('a user save and its revision read-back share a slot ahead of the remaining background reads', async () => {
  const network = holdRequests();
  render(<WorkflowBindingPanel {...props} />);
  await network.finish(permissions(0), [row]);
  fireEvent.click(screen.getByRole('switch', { name: '启用绑定：流程 0' }));
  expect(urls()).toEqual([0, 1, 2, 3].map(permissions));
  const put = route(0, 'permissions/1/version-config');
  await network.finish(permissions(1), [row]);
  expect(urls().at(-1)).toBe(put);
  await network.finish(put, { ok: true, permissionId: 1, bindingRevision: '2' });
  expect(urls().at(-1)).toBe(permissions(0));
  await network.finish(permissions(0), [{ ...row, bindingEnabled: 0, bindingRevision: '2' }]);
  expect(screen.getByRole('switch', { name: '启用绑定：流程 0' })).not.toBeChecked();
  expect(network.peak()).toBe(3);
});

test.each(['unmount', 'change target'])(
  '%s aborts in-flight reads and discards queued permissions, releases and saves',
  async (change) => {
    const network = holdRequests();
    const panel = render(<WorkflowBindingPanel {...props} />);
    await network.finish(permissions(0), [row]);
    fireEvent.click(screen.getByRole('switch', { name: '启用绑定：流程 0' }));
    if (change === 'unmount') panel.unmount();
    else panel.rerender(<WorkflowBindingPanel {...props} botOwnerId={undefined} />);
    expect(request.mock.calls.every(([, options]) => options?.signal?.aborted)).toBe(true);
    // Even a transport that ignores abort cannot start old queued work when its responses arrive.
    for (const url of [...network.pending.keys()]) await network.finish(url, [row]);
    expect(urls()).toEqual([0, 1, 2, 3].map(permissions));
  },
);

test.each([
  [undefined, 'owner'],
  ['bot', undefined],
  ['bot:wrong', 'owner'],
  ['*', 'owner'],
])('no management reads on mount, refresh or expand for inexact target (%s, %s)', async (botId, botOwnerId) => {
  render(<WorkflowBindingPanel {...props} botId={botId} botOwnerId={botOwnerId} />);
  fireEvent.click(screen.getByRole('button', { name: '刷新绑定' }));
  fireEvent.click(screen.getByRole('button', { name: '发布版本：流程 0' }));
  expect(await screen.findByText('默认运行版本：未读取')).toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
});
