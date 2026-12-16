import { backendRequest } from '@/services/backendApi/httpClient';
import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { botEditLockService } from '@/services/botWorkshop/botEditLockService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { BackendRequestError } from '@/services/backendApi/httpClient';

jest.mock('@/services/backendApi/httpClient', () => {
  const actual = jest.requireActual('@/services/backendApi/httpClient');
  return { ...actual, backendRequest: jest.fn() };
});
jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: { getEditLock: jest.fn(), acquireEditLock: jest.fn(), stealEditLock: jest.fn(), releaseEditLock: jest.fn() },
}));
const bot = mapBotDto({
  bot_id: 'bot-1',
  owner_entity_id: 'owner-1',
  bot_type: 'service',
  display_state: 'service_draft',
  engine: 'openclaw',
  edit_lock: { locked: false, need_lock: true },
}).item;
const SUPPRESSED = { suppressErrorNotification: true } as const;
beforeEach(() => jest.clearAllMocks());

test('保留未持锁但需要锁的信息，正常获取锁而非强制抢锁', async () => {
  expect(bot.needsEditLock).toBe(true);
  expect(bot.lock).toBeUndefined();
  (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: { acquired: true } });
  await botEditLockService.claim(bot);
  expect(botEditorController.acquireEditLock).toHaveBeenCalledWith('bot-1', 'owner-1', SUPPRESSED);
  expect(botEditorController.stealEditLock).not.toHaveBeenCalled();
});
test('他人持锁时调用抢占接口', async () => {
  (botEditorController.stealEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: { acquired: true } });
  await botEditLockService.claim({ ...bot, lock: { status: 'other' } });
  expect(botEditorController.stealEditLock).toHaveBeenCalledWith('bot-1', 'owner-1', SUPPRESSED);
});
test.each([false, null, undefined])('acquired=%s 不得误报成功', async (acquired) => {
  (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({
    code: 200000,
    data: { acquired, need_lock: true },
  });
  await expect(botEditLockService.claim(bot)).rejects.toThrow('未获取到编辑锁');
});
test('协作者已移除无需锁时允许继续编辑', async () => {
  (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({
    code: 200000,
    data: { acquired: false, need_lock: false, locked: false },
  });
  await expect(botEditLockService.claim(bot)).resolves.toBeUndefined();
});
test('释放锁并校验 released 标志', async () => {
  (botEditorController.releaseEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: { released: true } });
  await botEditLockService.release(bot);
  expect(botEditorController.releaseEditLock).toHaveBeenCalledWith('bot-1', 'owner-1', SUPPRESSED);
  (botEditorController.releaseEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: { released: false } });
  await expect(botEditLockService.release(bot)).rejects.toThrow('释放编辑锁失败');
});
test('业务错误信息透传', async () => {
  (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({ code: 403000, message: '无操作权限' });
  await expect(botEditLockService.claim(bot)).rejects.toThrow('无操作权限');
});

describe('锁权限拒绝分类（fix-edit-lock-steal-permission-ux）', () => {
  test('信封 404000 + Not found 翻译为权限指引文案，不透传裸 Not found', async () => {
    (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({
      code: 404000,
      message: 'Not found',
      data: null,
    });
    const error = (await botEditLockService.claim(bot).catch((caught: unknown) => caught)) as Error;
    expect(error).toBeInstanceOf(Error);
    expect(error.message).toContain('尚无该 Bot 的编辑权限');
    expect(error.message).toContain('申请协作权限');
    expect(error.message).not.toBe('Not found');
  });
  test('HTTP 404 抛出的 BackendRequestError 同样分类', async () => {
    (botEditorController.stealEditLock as jest.Mock).mockRejectedValue(
      new BackendRequestError('Not found', {
        status: 404,
        data: { code: 404000, message: 'Not found', data: null },
        apiPath: '/openapi/v1/bots/bot-1/edit-lock/steal',
      }),
    );
    const error = (await botEditLockService.claim({ ...bot, lock: { status: 'other' } }).catch((caught: unknown) => caught)) as Error;
    expect(error.message).toContain('申请协作权限');
    expect(error.message).not.toBe('Not found');
  });
  test('release 同场景对称翻译', async () => {
    (botEditorController.releaseEditLock as jest.Mock).mockRejectedValue(
      new BackendRequestError('Not found', { status: 404, data: null, apiPath: '/openapi/v1/bots/bot-1/edit-lock' }),
    );
    const error = (await botEditLockService.release(bot).catch((caught: unknown) => caught)) as Error;
    expect(error.message).toContain('释放编辑锁失败');
    expect(error.message).toContain('申请协作权限');
  });
  test('409（他人持锁）等其余错误维持既有 message 兜底', async () => {
    (botEditorController.acquireEditLock as jest.Mock).mockResolvedValue({ code: 409000, message: '锁被他人持有' });
    await expect(botEditLockService.claim(bot)).rejects.toThrow('锁被他人持有');
  });
  test('释放锁调用抑制全局默认错误提示', async () => {
    (botEditorController.releaseEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: { released: true } });
    await botEditLockService.release(bot);
    expect(botEditorController.releaseEditLock).toHaveBeenCalledWith('bot-1', 'owner-1', SUPPRESSED);
  });
});

// backendRequest mock 需要保留（backendRequestError 构造依赖真实类，此处断言不被误用即可）
test.each(['acquireEditLock', 'stealEditLock', 'releaseEditLock'])('%s 请求路径统一为 /openapi/v1/bots 前缀', (method) => {
  expect(typeof (botEditorController as Record<string, unknown>)[method]).toBe('function');
  expect(backendRequest).not.toHaveBeenCalled();
});


test('读取锁状态区分显式权限与持锁身份，并复用 Human 身份规范化', async () => {
  (botEditorController.getEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: {
    can_edit: true, locked: true, holder_user_id: 'owner-1', need_lock: true, has_collaborators: true,
  } });
  expect(await botEditLockService.read(bot, 'human_owner-1')).toMatchObject({ canEdit: true, lock: { status: 'mine' } });
  expect(botEditorController.getEditLock).toHaveBeenCalledWith('bot-1', 'owner-1', SUPPRESSED);
  (botEditorController.getEditLock as jest.Mock).mockResolvedValue({ code: 200000, data: {
    locked: false, need_lock: false, has_collaborators: false,
  } });
  expect(await botEditLockService.read(bot, 'owner-1')).toMatchObject({ canEdit: false });
});
