// 只读闸口(bot-detail-readonly-invariant):把"只读状态下不可发配置写请求"从各编辑面板
// 自律 disable 的分布式保证,收敛为编辑 service 层的单点不变式。面板的 editable 传导仍是
// 一等 UX 表达,但安全职责全部下沉到这里;试运行验证入口的整页蒙层因此不再必要。
//
// 设计要点(见 openspec/changes/bot-detail-readonly-invariant/design.md D1-D3):
// - 分类完备性由类型强制:两张分类表必须覆盖对应 service 的全部方法(Record 注解,
//   缺项/多项都会 typecheck 失败),service 新增方法时被迫在此登记分类——防腐化机制本体。
// - 闸口纯 throw、不自带提示:ReadonlyEditorError 携带稳定 toastKey(经 safeReportError
//   通道去重合并),由各调用路径既有 catch(act()→safeReportError、子 hook catch→toast.error)
//   产出唯一一次提示。此类错误未经过协议层(httpClient),不得伪造 alreadyHandled 标记,
//   否则 act() 的提示会被吞、拒绝变得不可见。
// - Proxy 惰性转发:两个 service 均为无 this 的对象字面量,调用点在闭包内按 prop 取方法,
//   只拦截 _get_ 即可在网络请求发出前拒绝;未登记的运行时未知键(Symbol/jest 探针等)直通,
//   完备性由 typecheck 承担,不靠运行时兜底。
import { botAdvancedConfigService } from './botAdvancedConfigService';
import { botEditorService } from './botEditorService';

export type BotEditorService = typeof botEditorService;
export type BotAdvancedConfigService = typeof botAdvancedConfigService;

/** mutating=配置写(只读时拒绝);readonly=读(直通);lifecycle=生命周期动作(刻意豁免,如发布/取消试运行)。 */
export type EditorServiceMethodKind = 'readonly' | 'mutating' | 'lifecycle';

/** ReadonlyEditorError 的稳定去重键:经 notifyError 冷静窗合并连点风暴。 */
export const READONLY_EDITOR_TOAST_KEY = 'bot-editor-readonly-rejection';

/** 只读闸口拒绝错误:任何配置写方法在 editable=false 下被取用时抛出,网络请求不会发出。 */
export class ReadonlyEditorError extends Error {
  readonly toastKey = READONLY_EDITOR_TOAST_KEY;
  constructor() {
    super('当前为只读模式，操作已拒绝');
    this.name = 'ReadonlyEditorError';
  }
}

export function isReadonlyEditorError(err: unknown): err is ReadonlyEditorError {
  return err instanceof ReadonlyEditorError;
}

/**
 * 产出由 isEditable 门控的编辑 service 代理实例。分类表必须逐方法覆盖 service
 * (Record<keyof TService, kind> 注解强制),漏分类即 typecheck 失败。
 */
export function createEditorGate<TService extends object>(
  service: TService,
  classification: Record<keyof TService, EditorServiceMethodKind>,
  isEditable: () => boolean,
): TService {
  return new Proxy(service, {
    get(target, property, receiver) {
      if (classification[property as keyof TService] === 'mutating' && !isEditable()) {
        throw new ReadonlyEditorError();
      }
      return Reflect.get(target, property, receiver);
    },
  });
}

// botEditorService 分类表(53 项):配置写/读/生命周期动作三桶。
// 生命周期桶(lifecycle)是刻意豁免:发布、取消试运行、回退草稿等动作走发布流程方(PublishProgressModal
// 等),不经编辑 hook 装配的 gated 实例;在此登记只为被完备性约束强制分类,语义留档。
const botEditorServiceClassification: Record<keyof BotEditorService, EditorServiceMethodKind> = {
  getCallerContext: 'readonly',
  updateMcpCallType: 'mutating',
  registerRenderScreenLibraries: 'readonly',
  load: 'readonly',
  searchSkillCenterSkills: 'readonly',
  loadCapabilityCandidates: 'readonly',
  toggleSkill: 'mutating',
  deleteSkill: 'mutating',
  uploadSkill: 'mutating',
  uploadSkillFolder: 'mutating',
  setMcpActive: 'mutating',
  createSkillSet: 'mutating',
  updateSkillSet: 'mutating',
  deleteSkillSet: 'mutating',
  setSkillSetActive: 'mutating',
  setSkillSetSkill: 'mutating',
  addSkillCenterReferences: 'mutating',
  setSkillSetMcp: 'mutating',
  createDirectory: 'mutating',
  listResources: 'readonly',
  deleteResource: 'mutating',
  uploadResource: 'mutating',
  previewResource: 'readonly',
  downloadResource: 'readonly',
  downloadResourceDirectory: 'readonly',
  createScreen: 'mutating',
  updateScreen: 'mutating',
  deleteScreen: 'mutating',
  listLifecycle: 'readonly',
  upgradeLifecycle: 'lifecycle',
  advanceLifecycle: 'lifecycle',
  approvePublication: 'lifecycle', // 手动模式批次确认,经发布进度方调用,不走编辑 hook
  restartLifecycle: 'lifecycle',
  cancelStaging: 'lifecycle',
  offlineLifecycle: 'lifecycle',
  retryLifecycle: 'lifecycle',
  resetToDraft: 'lifecycle',
  deleteLifecycleDraft: 'lifecycle',
  getPublishProgress: 'readonly',
  canRollbackPublication: 'readonly',
  rollbackPublication: 'lifecycle',
  retryFailedDevices: 'lifecycle', // 发布失败设备级重试,经发布进度方调用,不走编辑 hook
  createRoutine: 'mutating',
  updateRoutine: 'mutating',
  deleteRoutine: 'mutating',
  runRoutine: 'lifecycle', // "立即执行一次"是动作而非配置编辑,经定时任务详情方调用,不走编辑 hook
  listRoutineRuns: 'readonly',
  listRoutineModels: 'readonly',
  saveEngineConfig: 'mutating',
  loadEngineConfig: 'readonly',
  loadDefaultEngineConfig: 'readonly',
  loadApproval: 'readonly',
  saveApproval: 'lifecycle', // 发布审批开关属发布流程(useBotPublishApproval),非详情页配置编辑
};

// botAdvancedConfigService 分类表(7 项)。
const botAdvancedConfigServiceClassification: Record<keyof BotAdvancedConfigService, EditorServiceMethodKind> = {
  listIdentityFiles: 'readonly',
  getIdentityFile: 'readonly',
  saveIdentityFile: 'mutating',
  listChannels: 'readonly',
  createChannel: 'mutating',
  updateChannel: 'mutating',
  setChannelStatus: 'mutating',
  deleteChannel: 'mutating',
};

/** 两个编辑 service 的分类表导出:仅供 createEditorGate 装配处与分类完备性测试使用。 */
export const editorServiceClassifications = {
  botEditor: botEditorServiceClassification,
  botAdvancedConfig: botAdvancedConfigServiceClassification,
} as const;
