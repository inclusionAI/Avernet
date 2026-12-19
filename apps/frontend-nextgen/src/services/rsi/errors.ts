import { RsiRequestKeyError } from '@/utils/rsiRequestKey';

/** Keep deployment failures explicit without exposing raw upstream messages. */
/** 后端信封里的领域错误码（无则 null），供调用方按码分流。 */
export function rsiDomainCode(error: unknown): string | null {
  return (
    (error as { data?: { error?: { code?: string } } } | null | undefined)?.data?.error?.code ?? null
  );
}

/** Only this exact pre-Run rejection makes it safe to release a submission key. */
export function isRsiBindingCheckRejected(error: unknown): boolean {
  return error instanceof Error && 'status' in error && error.status === 422
    && rsiDomainCode(error) === 'binding_check_failed';
}

export function rsiErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof RsiRequestKeyError) return error.message;
  if (error instanceof Error && error.message.startsWith('当前会话未解析出用户身份')) {
    return error.message;
  }
  if (error instanceof Error && 'status' in error && error.status === 401) {
    return '登录凭证未被服务接受（401）。请在当前浏览器、当前站点重新登录后核对操作记录。';
  }
  if (error instanceof Error && 'status' in error && error.status === 403) {
    return '当前身份无权操作此 Bot（403）。请核对登录账号与 Bot 归属，不要反复提交。';
  }
  if (isRsiBindingCheckRejected(error)) {
    return '绑定校验失败（422）。请核对已注册策略及版本、允许修改范围、参数和预算后重新读取并保存配置；本次提交未创建任务。';
  }
  const domainCode = rsiDomainCode(error);
  if (domainCode === 'no_genome_baseline') {
    return '这个 Bot 还没有基因组基线（没有 active 版本）。保存配置时会自动以当前配置建立初始基线；请重试，或换用有权限的账号。';
  }
  if (error instanceof Error && 'status' in error && error.status === 409) {
    return '操作冲突（409）。保存配置需重新读取后再编辑；提交任务请先核对已有运行，重试会复用原幂等键。';
  }
  if (error instanceof Error && 'status' in error && error.status === 503) {
    return 'RSI 服务未接通或暂不可用，当前无法确认任务状态。请检查部署与路由，不要重复创建任务。';
  }
  return fallback;
}

/** Genome is served by Backend; a 503 must not be mislabeled as an Evolution outage. */
export function genomeErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && (
    error.message.startsWith('当前会话未解析出用户身份') ||
    ('status' in error && (error.status === 401 || error.status === 403))
  )) return rsiErrorMessage(error, fallback);
  return fallback;
}
