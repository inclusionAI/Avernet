/** @jest-environment jsdom */
import type { DeliveryStatusView } from '@/domain/collaboration/types';
import { useMessageDeliveries } from '@/pages/Workspace/hooks/useMessageDeliveries';
import { querySessionDeliveries } from '@/services/backendApi/collaboration/deliveryController';
import { createSessionToken, listSessionMessages } from '@/services/backendApi/collaboration/sessionController';
import { createGroupChatProvider } from '@/services/workspace/groupChatProvider';
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/backendApi/collaboration/sessionController');
jest.mock('@/services/backendApi/collaboration/deliveryController');
jest.mock('@tc-chat/adapters', () => ({ GroupChatProvider: class {} }));

const queued: DeliveryStatusView = {
  delivery_id: 'd', message_id: 'm', target_bot_id: 'bot', flow_kind: 'group', kind: 'send',
  status: 'queued', state_version: 1, run_id: null, wait_reason: 'prior_message_running', admission_error: null,
};
const send = { type: 'req', method: 'chat.send', id: 'request', params: { message: '用户问题' } };
const ack = {
  type: 'res', ok: true, id: send.id,
  payload: { queue_admission: { message_id: 'm', deliveries: [
    queued, { ...queued, delivery_id: 'inject', kind: 'inject' }, { ...queued, delivery_id: 'other', message_id: 'other' },
  ] } },
};
const event = (row: DeliveryStatusView) => ({ type: 'event', event: 'message.delivery.updated', payload: row });

function setup(liveEnabled = true, identityId = 'human_1') {
  const forwarded = jest.fn<(frame: unknown) => void>();
  const transport = { send: jest.fn<(frame: unknown) => Promise<void>>().mockResolvedValue(undefined), onMessage: forwarded };
  const inner = {
    isConnected: true, transport, disconnect: jest.fn(),
    connect: jest.fn<() => Promise<void>>().mockResolvedValue(undefined),
    subscribeToConnectionStatus: () => () => {},
  };
  const provider = createGroupChatProvider({
    sessionId: 'session', groupId: 'group', identityId, wsOrigin: 'wss://test.example', liveEnabled,
    createSdkProvider: () => inner as never,
  });
  return { provider, transport, forwarded };
}

describe('协作投递同步', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(createSessionToken).mockResolvedValue({
      code: 20000, message: '', request_id: 'token', data: { token: 'test-token', expires_at: 999 },
    });
    jest.mocked(listSessionMessages).mockResolvedValue({
      code: 20000, message: '', request_id: 'history', data: [
        { id: 'm', timestamp: 1, content: '用户问题', sender: 'human_1', role: 'user', message_type: 'human' },
      ],
    });
    jest.mocked(querySessionDeliveries).mockResolvedValue([queued]);
  });
  afterEach(() => { jest.useRealTimers(); });

  it('关联在途 chat.send 回执，排除无关响应、上下文注入和重放，继续透传 SDK', async () => {
    const { provider, transport, forwarded } = setup();
    const { result } = renderHook(() => useMessageDeliveries(provider, 'session'));
    await provider.connect();
    await transport.send(send);
    act(() => transport.onMessage({ ...ack, id: 'other' }));
    expect(result.current.queuedDeliveries).toHaveLength(0);
    act(() => transport.onMessage(ack));
    expect(result.current.queuedDeliveries).toEqual([expect.objectContaining({ delivery_id: 'd', content_preview: '用户问题' })]);
    expect(forwarded).toHaveBeenCalledWith(ack);
    act(() => transport.onMessage(event(queued)));
    expect(result.current.queuedDeliveries).toHaveLength(1);
    act(() => transport.onMessage(event({ ...queued, state_version: 2, status: 'running' })));
    expect(result.current.queuedDeliveries).toHaveLength(0);
    expect(result.current.processingDeliveries).toHaveLength(1);
    await act(async () => { await provider.loadHistory(); });
    expect(result.current.processingDeliveries).toHaveLength(1);
  });

  it('实时终态先到，延迟回执和旧历史不能恢复已结束的排队项', async () => {
    jest.useFakeTimers();
    const { provider, transport } = setup();
    const { result } = renderHook(() => useMessageDeliveries(provider, 'session'));
    await provider.connect();
    await transport.send(send);
    act(() => transport.onMessage(event({ ...queued, state_version: 3, status: 'completed' })));
    act(() => { jest.advanceTimersByTime(3100); });
    act(() => transport.onMessage(ack));
    await act(async () => { await provider.loadHistory(); });
    expect(result.current.activeDeliveries).toHaveLength(0);
  });

  it('未加入时复用授权历史快照，不连 WS，切换身份清空旧预览', async () => {
    jest.mocked(querySessionDeliveries).mockResolvedValue([
      { ...queued, content_preview: '可见内容' }, { ...queued, delivery_id: 'other', message_id: 'other' },
    ]);
    const { provider } = setup(false);
    const { result, rerender } = renderHook((current) => useMessageDeliveries(current, 'session'), { initialProps: provider });
    await act(async () => { await provider.connect(); await provider.loadHistory(); });
    expect(createSessionToken).not.toHaveBeenCalled();
    expect(querySessionDeliveries).toHaveBeenCalledTimes(1);
    expect(querySessionDeliveries).toHaveBeenCalledWith('session', ['m']);
    expect(result.current.queuedDeliveries).toEqual([expect.objectContaining({ content_preview: '可见内容' })]);
    rerender(setup(false, 'another').provider);
    expect(result.current.activeDeliveries).toHaveLength(0);
  });

  it('历史投递查询失败不阻塞消息加载，不推测排队状态', async () => {
    jest.mocked(querySessionDeliveries).mockRejectedValueOnce(new Error('unavailable'));
    const { provider } = setup(false);
    const { result } = renderHook(() => useMessageDeliveries(provider, 'session'));
    await expect(provider.loadHistory()).resolves.toHaveLength(1);
    expect(result.current.activeDeliveries).toHaveLength(0);
  });

  it('切换消息视角后，清除已有预览并丢弃旧视角在途的历史和发送回执', async () => {
    const { provider, transport } = setup();
    const { result } = renderHook(() => useMessageDeliveries(provider, 'session'));
    await provider.connect();
    await transport.send(send);
    act(() => transport.onMessage(event(queued)));
    expect(result.current.queuedDeliveries).toHaveLength(1);
    let finish!: (rows: DeliveryStatusView[]) => void;
    jest.mocked(querySessionDeliveries).mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const history = provider.loadHistory();
    await Promise.resolve();
    expect(querySessionDeliveries).toHaveBeenCalled();
    act(() => provider.invalidateDeliveryScope());
    expect(result.current.activeDeliveries).toHaveLength(0);
    act(() => transport.onMessage(ack));
    await act(async () => { finish([queued]); await history; });
    expect(result.current.activeDeliveries).toHaveLength(0);
    await act(async () => { await provider.loadHistory(); });
    expect(result.current.queuedDeliveries).toHaveLength(1);
  });
});
