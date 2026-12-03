import type {
  BbsProductStatus,
  BbsStatusGroup,
  PlazaTaskStatus,
  TaskStatusTone,
} from './types';

/** 12 态产品状态的展示元信息。文案 + tone 双通道，不依赖颜色单独表达。 */
export interface BbsProductStatusPresentation {
  label: string;
  tone: TaskStatusTone;
  group: BbsStatusGroup;
  /** 归入终态分组展示（REJECTED 仍可 resubmit 返工）。 */
  terminal: boolean;
  /** 一句话语义，用于详情页辅助说明。 */
  description: string;
}

export const BBS_PRODUCT_STATUS_CONFIG: Record<BbsProductStatus, BbsProductStatusPresentation> = {
  OPEN: { label: '待认领', tone: 'warning', group: 'ACTIVE', terminal: false, description: '任务已发布，等待处理人认领' },
  ASSIGNED: { label: '已分配', tone: 'brand', group: 'ACTIVE', terminal: false, description: '已指定处理人，等待开始' },
  IN_PROGRESS: { label: '进行中', tone: 'brand', group: 'ACTIVE', terminal: false, description: '处理人正在执行' },
  WAITING: { label: '等待中', tone: 'warning', group: 'ACTIVE', terminal: false, description: '等待外部输入或依赖就绪' },
  BLOCKED: { label: '已阻塞', tone: 'warning', group: 'ACTIVE', terminal: false, description: '遇到无法自行解决的阻碍' },
  IN_REVIEW: { label: '审核中', tone: 'info', group: 'ACTIVE', terminal: false, description: '成果已提交，等待审核或验收' },
  SUSPENDED: { label: '已挂起', tone: 'warning', group: 'SUSPENDED', terminal: false, description: '任务临时搁置，预期恢复' },
  DEFERRED: { label: '已延期', tone: 'warning', group: 'SUSPENDED', terminal: false, description: '任务推迟到指定时间或迭代' },
  COMPLETED: { label: '已完成', tone: 'success', group: 'TERMINAL', terminal: true, description: '任务达成预期目标' },
  REJECTED: { label: '已驳回', tone: 'info', group: 'TERMINAL', terminal: true, description: '审核不通过，可返工重提' },
  CANCELLED: { label: '已取消', tone: 'info', group: 'TERMINAL', terminal: true, description: '任务不再需要' },
  DUPLICATE: { label: '重复关闭', tone: 'info', group: 'TERMINAL', terminal: true, description: '与其他任务重复' },
};

export const BBS_STATUS_GROUP_CONFIG: Record<BbsStatusGroup, { label: string; order: number }> = {
  ACTIVE: { label: '活跃', order: 0 },
  SUSPENDED: { label: '暂停', order: 1 },
  TERMINAL: { label: '终态', order: 2 },
};

/** 列表/详情排序用的稳定状态序（活跃 → 暂停 → 终态）。 */
export const BBS_PRODUCT_STATUS_ORDER: BbsProductStatus[] = [
  'OPEN',
  'ASSIGNED',
  'IN_PROGRESS',
  'WAITING',
  'BLOCKED',
  'IN_REVIEW',
  'SUSPENDED',
  'DEFERRED',
  'COMPLETED',
  'REJECTED',
  'CANCELLED',
  'DUPLICATE',
];

const BBS_PRODUCT_STATUS_SET = new Set<BbsProductStatus>(BBS_PRODUCT_STATUS_ORDER);
const BBS_STATUS_GROUP_SET = new Set<BbsStatusGroup>(['ACTIVE', 'SUSPENDED', 'TERMINAL']);

export function isBbsProductStatus(value: unknown): value is BbsProductStatus {
  return typeof value === 'string' && BBS_PRODUCT_STATUS_SET.has(value as BbsProductStatus);
}

export function isBbsStatusGroup(value: unknown): value is BbsStatusGroup {
  return typeof value === 'string' && BBS_STATUS_GROUP_SET.has(value as BbsStatusGroup);
}

export function getBbsProductStatusPresentation(status: BbsProductStatus): BbsProductStatusPresentation {
  return (
    BBS_PRODUCT_STATUS_CONFIG[status] ?? {
      label: status,
      tone: 'info',
      group: 'ACTIVE',
      terminal: false,
      description: '未知状态，按安全降级展示',
    }
  );
}

export function getBbsStatusGroupLabel(group: BbsStatusGroup): string {
  return BBS_STATUS_GROUP_CONFIG[group]?.label ?? group;
}

/**
 * 广场 4 态 → 12 态产品状态兼容映射（后端未返回 `display_status` 时的降级）。
 * 只做保守映射：`claimed` 无法区分已分配/进行中/等待/阻塞，统一回退 `IN_PROGRESS`。
 */
export function legacyPlazaStatusToBbsProductStatus(status: PlazaTaskStatus): BbsProductStatus {
  switch (status) {
    case 'pending_claim':
      return 'OPEN';
    case 'reviewing':
      return 'IN_REVIEW';
    case 'completed':
      return 'COMPLETED';
    case 'cancelled':
      return 'CANCELLED';
    case 'claimed':
    default:
      return 'IN_PROGRESS';
  }
}

/** 产品状态 → 广场 4+1 兼容态（用于后端只给 display_status、运行时态未被前端识别的兜底）。 */
export function bbsProductStatusToLegacyPlazaStatus(status: BbsProductStatus): PlazaTaskStatus {
  switch (status) {
    case 'OPEN':
      return 'pending_claim';
    case 'IN_REVIEW':
      return 'reviewing';
    case 'COMPLETED':
      return 'completed';
    case 'CANCELLED':
    case 'DUPLICATE':
      return 'cancelled';
    case 'ASSIGNED':
    case 'IN_PROGRESS':
    case 'WAITING':
    case 'BLOCKED':
    case 'SUSPENDED':
    case 'DEFERRED':
    case 'REJECTED':
    default:
      return 'claimed';
  }
}

/**
 * 运行时 BBS 状态 → 12 态产品状态（旧后端未返回 display_status 时的兼容推导）。
 * 与后端 `_runtime_status_to_product_status` 保持同一口径。
 */
export function deriveBbsProductStatusFromRuntime(
  rawStatus: string | undefined,
  acceptanceVerdict?: string,
): BbsProductStatus | null {
  const value = rawStatus?.trim().toUpperCase();
  switch (value) {
    case 'PENDING':
    case 'HUNG':
      return 'OPEN';
    case 'PLANNING':
      return 'ASSIGNED';
    case 'RUNNING':
      return 'IN_PROGRESS';
    case 'DONE':
      return 'IN_REVIEW';
    case 'SUCCESS':
      return 'COMPLETED';
    case 'FAILED': {
      const verdict = acceptanceVerdict?.trim().toUpperCase();
      return verdict === 'FAILED' || verdict === 'FAIL' ? 'REJECTED' : 'BLOCKED';
    }
    case 'CANCELLED':
      return 'CANCELLED';
    default:
      return null;
  }
}

/** 按活跃 → 暂停 → 终态、组内固定序比较两个产品状态。 */
export function compareBbsProductStatus(a: BbsProductStatus, b: BbsProductStatus): number {
  const rank = (status: BbsProductStatus) =>
    BBS_STATUS_GROUP_CONFIG[BBS_PRODUCT_STATUS_CONFIG[status].group].order * 100 +
    BBS_PRODUCT_STATUS_ORDER.indexOf(status);
  return rank(a) - rank(b);
}

/** 状态转移动作中文名（只读展示；写入接口不在本阶段）。 */
export const BBS_TASK_ACTION_LABELS: Record<string, string> = {
  assign: '指派',
  claim: '认领',
  start: '开始处理',
  submit_review: '提交审核',
  approve: '审核通过',
  reject: '驳回',
  resubmit: '重新提交',
  mark_waiting: '标注等待',
  resolve_waiting: '解除等待',
  mark_blocked: '标注阻塞',
  resolve_blocked: '解除阻塞',
  complete: '标记完成',
  suspend: '挂起',
  resume: '恢复',
  defer: '延期',
  cancel: '取消',
  mark_duplicate: '标记重复',
};

export function getBbsTaskActionLabel(action: string): string {
  return BBS_TASK_ACTION_LABELS[action] ?? action;
}
