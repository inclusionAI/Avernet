import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import { callbackCompensationCapabilities as capabilities, callbackCompensationPreview as preview } from './fixtures';
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => ({ actorId: 'blocked-admin', scopeKey: 'blocked', generation: 1 }),
}));
vi.mock('../../../api/callback-compensation', () => ({ callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), execute: vi.fn() } }));
const service = vi.mocked(callbackCompensationService);
beforeEach(() => { vi.resetAllMocks(); service.preview.mockResolvedValue(preview); });
afterEach(() => vi.useRealTimers());
it('keeps explicit false capabilities safely inspectable without suggesting any new schema migration', async () => {
  vi.useFakeTimers();
  service.capabilities.mockResolvedValue({ ...capabilities, canPreview: false, executionEnabled: false, blockedReasons: ['EXECUTION_DISABLED'] });
  await act(async () => { render(<CallbackCompensation workflowId="wf/a" />); });
  fireEvent.click(screen.getByRole('button', { name: '终态回调补偿' }));
  const dialog = screen.getByRole('dialog');
  expect(screen.getByText('预览和执行均已暂停')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '生成预览' })).toBeDisabled();
  expect(dialog).not.toHaveTextContent(/v160|数据表|迁移/);
  service.capabilities.mockResolvedValue(capabilities);
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(screen.getByRole('button', { name: '生成预览' })).toBeEnabled();
  expect(service.preview).not.toHaveBeenCalled(); expect(service.execute).not.toHaveBeenCalled();
});
it('allows read-only preview when execution is disabled and never enables selection', async () => {
  service.capabilities.mockResolvedValue({ ...capabilities, executionEnabled: false, blockedReasons: ['EXECUTION_DISABLED'] });
  await act(async () => { render(<CallbackCompensation workflowId="wf/a" />); });
  fireEvent.click(screen.getByRole('button', { name: '终态回调补偿' }));
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  await screen.findByText('run-eligible');
  expect(screen.getByRole('checkbox', { name: '选择 run-eligible' })).toBeDisabled();
  expect(service.execute).not.toHaveBeenCalled();
});
