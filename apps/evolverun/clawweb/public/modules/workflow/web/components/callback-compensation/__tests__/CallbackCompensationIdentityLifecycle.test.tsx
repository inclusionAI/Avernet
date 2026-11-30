import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationDeferred as deferred,
  callbackCompensationPreview as preview,
} from './fixtures';

// Real identity hook + state + dialog: ordinary browser focus must not remount this subtree.
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({ isDevAuthMode: () => false }));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), create: vi.fn(), batch: vi.fn(), stop: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
const auth = (userId = 'lifecycle-admin', isAdmin = true) => ({ ok: true, json: async () => ({ userId, isAdmin }) });
const fetchMock = vi.fn();
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockResolvedValue(auth());
  service.capabilities.mockResolvedValue(capabilities);
  service.preview.mockResolvedValue(preview);
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
async function open() {
  fireEvent.click(await screen.findByRole('button', { name: '终态回调补偿' }));
  return screen.getByRole('dialog');
}

it.each(['focus', 'pageshow', 'storage'])('preserves the same dialog, draft and in-flight preview on unchanged %s revalidation', async (event) => {
  const read = deferred<typeof preview>();
  service.preview.mockReturnValueOnce(read.promise);
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  const dialog = await open();
  fireEvent.click(screen.getByRole('button', { name: '按运行 ID' }));
  fireEvent.change(screen.getByRole('textbox', { name: '运行 IDs（可选）' }), { target: { value: 'run-draft' } });
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  const signal = service.preview.mock.calls[0][2]!;
  const identity = deferred<ReturnType<typeof auth>>();
  fetchMock.mockReturnValueOnce(identity.promise);
  act(() => window.dispatchEvent(new Event(event)));
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(signal.aborted).toBe(false);
  expect(screen.getByRole('textbox', { name: '运行 IDs（可选）' })).toHaveValue('run-draft');
  await act(async () => identity.resolve(auth()));
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(signal.aborted).toBe(false);
  await act(async () => read.resolve(preview));
  expect(screen.getByText('run-eligible')).toBeInTheDocument();
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(service.capabilities).toHaveBeenCalledTimes(1);
});

it.each(['actor', 'role', 'failure', 'malformed'] as const)('still removes the dialog and aborts stale preview on %s revalidation', async (change) => {
  const read = deferred<typeof preview>();
  service.preview.mockReturnValueOnce(read.promise);
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  const signal = service.preview.mock.calls[0][2]!;
  fetchMock.mockResolvedValueOnce(change === 'actor' ? auth('other-admin') : change === 'role' ? auth('lifecycle-admin', false) :
    change === 'failure' ? { ok: false } : { ok: true, json: async () => ({ userId: null }) });
  act(() => window.dispatchEvent(new Event('focus')));
  // DOM removal can precede passive-effect cleanup; both invalidation guarantees must settle.
  await waitFor(() => {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(signal.aborted).toBe(true);
  });
  await act(async () => read.resolve(preview));
  expect(screen.queryByText('run-eligible')).not.toBeInTheDocument();
});

it('expires the retained identity after a hanging revalidation and never accepts the late response', async () => {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await open();
  const identity = deferred<ReturnType<typeof auth>>();
  fetchMock.mockReturnValueOnce(identity.promise);
  vi.useFakeTimers();
  act(() => window.dispatchEvent(new Event('focus')));
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(fetchMock.mock.calls.at(-1)![1].signal.aborted).toBe(true);
  await act(async () => identity.resolve(auth()));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('continues to invalidate hidden-document state rather than retaining sensitive preview across tab hiding', async () => {
  const read = deferred<typeof preview>();
  service.preview.mockReturnValueOnce(read.promise);
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  const signal = service.preview.mock.calls[0][2]!;
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  try {
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(signal.aborted).toBe(true);
    visibility.mockReturnValue('visible');
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    await open();
    expect(screen.getByRole('button', { name: '生成预览' })).toBeInTheDocument();
    await act(async () => read.resolve(preview));
    expect(screen.queryByText('run-eligible')).not.toBeInTheDocument();
  } finally { visibility.mockRestore(); }
});
