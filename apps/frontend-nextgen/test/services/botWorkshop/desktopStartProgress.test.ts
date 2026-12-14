import {
  deriveDesktopStartProgress,
  normalizeDesktopStartWaitingState,
} from '@/services/botWorkshop/desktopStartProgress';

test('waiting_device state renders 0% with 未启动 copy', () => {
  expect(
    deriveDesktopStartProgress({
      progress: '0',
      state: 'waiting_device',
      message: '未启动：等待设备就绪',
    }),
  ).toEqual({
    stepIndex: 0,
    outcome: 'running',
    percent: 0,
    message: '未启动：等待设备就绪',
    waitingState: 'waiting_device',
  });
});

test('waiting_daemon aliases render 0% with 等待中 copy', () => {
  for (const state of ['waiting_daemon', 'daemon_not_ready', 'machine_not_registered', 'machine_offline']) {
    expect(normalizeDesktopStartWaitingState(state)).toBe('waiting_daemon');
  }
  expect(deriveDesktopStartProgress({ progress: '0', state: 'machine_not_registered' })).toMatchObject({
    outcome: 'running',
    percent: 0,
    message: '等待中，本地服务尚未就绪',
    waitingState: 'waiting_daemon',
  });
});

test('normal downloading progress is not misclassified as waiting', () => {
  expect(
    deriveDesktopStartProgress({ status: 'downloading', progress: '35', message: 'claude_code downloading' }),
  ).toEqual({
    stepIndex: 1,
    outcome: 'running',
    percent: 35,
    message: 'claude_code downloading',
    detail: undefined,
  });
});
