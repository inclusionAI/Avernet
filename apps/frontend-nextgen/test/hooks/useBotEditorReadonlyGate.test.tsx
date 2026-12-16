/**
 * @jest-environment jsdom
 */
// 不变式层契约测试(bot-detail-readonly-invariant 5.3):经真实 useBotEditor
// 以 editable=false 装配,编程直调历史绕行路上的每条写路径,断言:
// ① 请求零发出(service mock 零调用) ②调用方收到 ReadonlyEditorError rejection
// ③无成功 toast(act() 契约:拒绝不得谎报成功)。editable=true 的对照行证明闸口开态直通。
import { useBotEditor } from '@/hooks/useBotEditor';
import { ReadonlyEditorError } from '@/services/botWorkshop/editorReadonlyGate';
import { act, renderHook, waitFor } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    load: jest.fn().mockResolvedValue({
      skills: [], skillSets: [], mcps: [], screens: [], routines: [], engineStatus: undefined,
      capabilityLoadError: undefined, errors: 0,
    }),
    getCallerContext: jest.fn().mockResolvedValue({ editable: false, mcpCallTypes: {} }),
    listResources: jest.fn().mockResolvedValue([]),
    loadEngineConfig: jest.fn().mockResolvedValue({}),
    loadDefaultEngineConfig: jest.fn().mockResolvedValue({}),
    // 以下全部为契约断言的"零调用"面:mutating 方法一个都不该被触达。
    toggleSkill: jest.fn(),
    deleteSkill: jest.fn(),
    uploadSkill: jest.fn(),
    uploadSkillFolder: jest.fn().mockResolvedValue({ id: 'skill-folder' }),
    setMcpActive: jest.fn(),
    createSkillSet: jest.fn(),
    updateSkillSet: jest.fn(),
    deleteSkillSet: jest.fn(),
    setSkillSetActive: jest.fn(),
    setSkillSetSkill: jest.fn(),
    addSkillCenterReferences: jest.fn(),
    setSkillSetMcp: jest.fn(),
    createDirectory: jest.fn(),
    deleteResource: jest.fn(),
    uploadResource: jest.fn(),
    createScreen: jest.fn(),
    updateScreen: jest.fn(),
    deleteScreen: jest.fn(),
    createRoutine: jest.fn(),
    updateRoutine: jest.fn(),
    deleteRoutine: jest.fn(),
    saveEngineConfig: jest.fn(),
    updateMcpCallType: jest.fn().mockResolvedValue('caller'),
  },
}));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn(), warning: jest.fn() } }));

import { botEditorService } from '@/services/botWorkshop/botEditorService';

const service = botEditorService as jest.Mocked<typeof botEditorService>;

function renderReadonlyEditor(editable: boolean) {
  return renderHook(() =>
    useBotEditor('bot-1', true, 'space-1', true, 'owner-1', true, 'cloud', 'openclaw', editable),
  );
}

afterEach(() => jest.clearAllMocks());

describe('editable=false:配置写路径零发出、 rejection 语义正确、不谎报成功', () => {
  it('act() 收口的写路径(toggleSkill/saveScreen/saveRoutine/deleteResource 等)被拒', async () => {
    const { result } = renderReadonlyEditor(false);
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await expect(result.current.toggleSkill({ id: 's' } as never)).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.saveScreen({} as never)).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.saveRoutine({} as never)).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.deleteResource('a.md')).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.createDirectory('d')).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.updateSkillSet('set-1', '新名')).rejects.toThrow(ReadonlyEditorError);
    });

    expect(service.toggleSkill).not.toHaveBeenCalled();
    expect(service.createScreen).not.toHaveBeenCalled();
    expect(service.updateScreen).not.toHaveBeenCalled();
    expect(service.createRoutine).not.toHaveBeenCalled();
    expect(service.deleteResource).not.toHaveBeenCalled();
    expect(service.createDirectory).not.toHaveBeenCalled();
    expect(service.updateSkillSet).not.toHaveBeenCalled();
    // act() 契约:拒绝不得产生成功 toast。
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('历史绕行路(uploadSkill/updateMcpCallType/saveEngineConfig/restoreDefaults/uploadSkillFolder)被拒', async () => {
    const { result } = renderReadonlyEditor(false);
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await expect(result.current.uploadSkill(new File([], 'a.md'))).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.updateMcpCallType('svc', 'owner')).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.saveEngineConfig()).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.restoreDefaultEngineConfig()).rejects.toThrow(ReadonlyEditorError);
      await expect(result.current.uploadSkillFolder([new File([], 's')])).rejects.toThrow(ReadonlyEditorError);
    });

    expect(service.uploadSkill).not.toHaveBeenCalled();
    expect(service.updateMcpCallType).not.toHaveBeenCalled();
    expect(service.saveEngineConfig).not.toHaveBeenCalled();
    expect(service.uploadSkillFolder).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('吞错的子 hook 路径(setSkillSetActive/toggleRoutine)虽不 rethrow,请求同样零发出', async () => {
    const { result } = renderReadonlyEditor(false);
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      // 内部 catch 吞掉 rejection,无异常冒出即视为通过——契约由"零调用+无成功 toast"承担。
      await result.current.setSkillSetActive({ id: 'set-1' } as never, true);
      await result.current.toggleRoutine({ id: 'r-1', enabled: false, name: 'r', timeoutSecs: 60 } as never);
    });

    expect(service.setSkillSetActive).not.toHaveBeenCalled();
    expect(service.updateRoutine).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('读路径不受闸口影响:load/listResources/getCallerContext 照常发出', async () => {
    const { result } = renderReadonlyEditor(false);
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(service.load).toHaveBeenCalledWith('bot-1', 'owner-1', 'cloud', 'openclaw', true);
    expect(service.listResources).toHaveBeenCalled();
    expect(service.getCallerContext).toHaveBeenCalledWith('bot-1', 'owner-1');
  });
});

describe('editable=true 对照:闸口开态写路径直通', () => {
  it('toggleSkill 与 saveEngineConfig 正常触达 service', async () => {
    const { result } = renderReadonlyEditor(true);
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.toggleSkill({ id: 's' } as never);
      await result.current.saveEngineConfig();
    });

    expect(service.toggleSkill).toHaveBeenCalledTimes(1);
    expect(service.saveEngineConfig).toHaveBeenCalledTimes(1);
  });
});
