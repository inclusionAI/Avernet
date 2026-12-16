// 只读闸口契约测试(bot-detail-readonly-invariant):
// 1. 分类完备性的运行时兜底——typecheck 的 Record<keyof T> 注解是第一道防线,
//    这里用运行时枚举防止绕过类型(e.g. as any)的漂移,并锁定 punktu 语义桶不被偷改。
// 2. 闸口机制:mutating 只读拒、readonly/lifecycle 直通、isEditable 动态读取。
// 分类桶语义:mutating=配置写(只读拒)/readonly=读(直通)/lifecycle=生命周期动作(刻意豁免)。
import {
  createEditorGate,
  editorServiceClassifications,
  isReadonlyEditorError,
  ReadonlyEditorError,
  READONLY_EDITOR_TOAST_KEY,
} from '@/services/botWorkshop/editorReadonlyGate';
import { botAdvancedConfigService } from '@/services/botWorkshop/botAdvancedConfigService';
import { botEditorService } from '@/services/botWorkshop/botEditorService';

// 分类表的运行时完备性:service 方法集合与分类键集合必须互为镜像。
// service 新增方法而未登记(或分类表写了不存在的方法)都会在此红——与 typecheck 防线双保险。
it('botEditorService 分类表运行时覆盖全部方法,无缺项无多余', () => {
  const serviceKeys = Object.keys(botEditorService).sort();
  const classifiedKeys = Object.keys(editorServiceClassifications.botEditor).sort();
  expect(classifiedKeys).toEqual(serviceKeys);
});

it('botAdvancedConfigService 分类表运行时覆盖全部方法,无缺项无多余', () => {
  const serviceKeys = Object.keys(botAdvancedConfigService).sort();
  const classifiedKeys = Object.keys(editorServiceClassifications.botAdvancedConfig).sort();
  expect(classifiedKeys).toEqual(serviceKeys);
});

// 三桶分类的锚点断言:防止把写方法偷挪进 readonly/lifecycle 桶绕过闸口。
it('关键配置写方法的分类锚点保持 mutating', () => {
  const mutatingAnchors = [
    'toggleSkill', 'deleteSkill', 'uploadSkill', 'uploadSkillFolder', 'setMcpActive',
    'createSkillSet', 'updateSkillSet', 'deleteSkillSet', 'setSkillSetActive', 'setSkillSetSkill',
    'addSkillCenterReferences', 'setSkillSetMcp', 'createDirectory', 'deleteResource', 'uploadResource',
    'createScreen', 'updateScreen', 'deleteScreen', 'createRoutine', 'updateRoutine', 'deleteRoutine',
    'saveEngineConfig', 'updateMcpCallType',
  ] as const;
  for (const key of mutatingAnchors) {
    expect([key, editorServiceClassifications.botEditor[key]]).toEqual([key, 'mutating'] as const);
  }
  // 只读侧锚点:浏览/加载/预览/下载不可被误分类(5.4:对话面板的 registerRenderScreenLibraries 属只读)。
  expect(editorServiceClassifications.botEditor.registerRenderScreenLibraries).toBe('readonly');
  expect(editorServiceClassifications.botEditor.listResources).toBe('readonly');
  expect(editorServiceClassifications.botEditor.load).toBe('readonly');
  // 生命周期豁免锚点:发布/取消试运行语义留档,闸口不拦生命周期流程。
  expect(editorServiceClassifications.botEditor.cancelStaging).toBe('lifecycle');
  expect(editorServiceClassifications.botEditor.advanceLifecycle).toBe('lifecycle');
});

it('只读时 mutating 方法取用即抛 ReadonlyEditorError,目标函数零调用', () => {
  const stub = { write: jest.fn(), read: jest.fn(), lifecycle: jest.fn() };
  const gated = createEditorGate(
    stub as never,
    { write: 'mutating', read: 'readonly', lifecycle: 'lifecycle' } as never,
    () => false,
  );
  expect(() => (gated as { write: () => void }).write()).toThrow(ReadonlyEditorError);
  expect(stub.write).not.toHaveBeenCalled();
  // 错误形状断言:捕获辅助函数把 expect 移出 try/catch,满足 jest/no-conditional-expect。
  const capture = () => {
    try {
      (gated as { write: () => void }).write();
    } catch (thrown) {
      return thrown;
    }
    return undefined;
  };
  const err = capture() as ReadonlyEditorError;
  expect(isReadonlyEditorError(err)).toBe(true);
  expect(err.toastKey).toBe(READONLY_EDITOR_TOAST_KEY);
  expect(err.message).toBe('当前为只读模式，操作已拒绝');
});

it('只读时 readonly 与 lifecycle 方法直通不受影响', () => {
  const stub = { write: jest.fn(), read: jest.fn(), lifecycle: jest.fn() };
  const gated = createEditorGate(
    stub as never,
    { write: 'mutating', read: 'readonly', lifecycle: 'lifecycle' } as never,
    () => false,
  );
  (gated as { read: () => void }).read();
  (gated as { lifecycle: () => void }).lifecycle();
  expect(stub.read).toHaveBeenCalledTimes(1);
  expect(stub.lifecycle).toHaveBeenCalledTimes(1);
  expect(stub.write).not.toHaveBeenCalled();
});

it('isEditable 经 getter 动态读取:同一 gated 实例随 editable 翻转开放/拒绝', () => {
  const stub = { write: jest.fn() };
  let editable = false;
  const gated = createEditorGate(stub as never, { write: 'mutating' } as never, () => editable);
  expect(() => (gated as { write: () => void }).write()).toThrow(ReadonlyEditorError);
  editable = true;
  (gated as { write: () => void }).write();
  expect(stub.write).toHaveBeenCalledTimes(1);
});

it('未登记分类的运行时未知键(如 then/Symbol 探针)直通,不误伤框架探测', () => {
  const stub = { write: jest.fn() };
  const gated = createEditorGate(stub as never, { write: 'mutating' } as never, () => false);
  // Proxy 的 then 探针(jest/awaitable 检查)不应触发只读拒绝。
  expect(() => Reflect.get(gated, 'then')).not.toThrow();
  expect(() => Reflect.get(gated, 'write')).toThrow(ReadonlyEditorError);
});
