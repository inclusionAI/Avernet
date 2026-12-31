import { AceLoginRedirectError, BackendRequestError } from '@/services/backendApi/httpClient';
import type { BackendApiEnvelope } from '@/services/backendApi/types';
import { extractFriendlyErrorMessage } from '@/utils/requestErrorHandler';

interface BindingTarget {
  type: 'bot' | 'group';
  id: string;
  name: string | null;
}

interface BindingConflictData {
  error_code?: string;
  conflicting_target?: BindingTarget;
  details?: { conflicting_target?: BindingTarget };
}

function bindingConflictMessage(target?: BindingTarget): string {
  if (
    !target ||
    (target.type !== 'bot' && target.type !== 'group') ||
    typeof target.id !== 'string' ||
    !target.id.trim() ||
    (target.name !== null && typeof target.name !== 'string')
  ) {
    return '该钉钉机器人已绑定。请填写其他机器人的 Robot Code，或先解绑再重试。';
  }
  const isBot = target.type === 'bot';
  const kind = isBot ? 'Bot' : 'BCN 协作群';
  const location = isBot ? '该 Bot 的「渠道管理」' : '该群的「钉钉机器人配置」';
  const name = target.name?.trim() || '未命名';
  return `该钉钉机器人已绑定到 ${kind}「${name}」（ID：${target.id}）。请在${location}中解绑，或更换 Robot Code。`;
}

export function bcnBindingErrorMessage(cause: unknown): string {
  if (cause instanceof AceLoginRedirectError) return '';
  if (!(cause instanceof BackendRequestError)) return '无法确认绑定结果，请检查网络并刷新绑定列表后重试。';
  if (cause.silent) return '';

  // Bot 接口使用固定英文文案，BCN 信封使用领域错误码。其他 409 也可能是 Bot 寻址冲突。
  const envelope = cause.data as BackendApiEnvelope<BindingConflictData> | undefined;
  const message = extractFriendlyErrorMessage(cause, '').trim();
  if (envelope?.data?.error_code === 'channel_binding_conflict' || message === 'Channel binding conflict') {
    return bindingConflictMessage(envelope?.data?.conflicting_target ?? envelope?.data?.details?.conflicting_target);
  }
  if (message === 'Bot ID is ambiguous; provide entity_id') {
    return '无法确定要绑定的 Bot，请刷新页面并重新选择 Bot。';
  }
  const code = Number(envelope?.code);
  const conflict = cause.status === 409 || Math.floor(code / 100) === 409 || Math.floor(code / 1000) === 409;
  if (conflict && /^active binding already exists for account_ref\b/i.test(message)) return bindingConflictMessage();
  if (conflict && (!message || message.toLowerCase() === 'conflict' || message === '绑定渠道失败')) {
    return '绑定冲突，请检查该 Robot Code 是否已绑定。如已绑定，请先解绑或更换机器人。';
  }
  if (message === 'Channel synchronization failed') {
    return 'BCN 渠道同步失败，请刷新绑定列表确认结果后再重试。';
  }
  if (message === 'Forbidden') return '当前账号没有绑定此渠道的权限，请联系 Bot 管理员。';
  if (message === 'Not found') return '找不到 Bot 或渠道，请刷新页面并确认访问权限。';
  if (message === 'Invalid request') return '绑定参数有误，请检查 Robot Code、app_key、app_secret 和卡片配置。';
  return message || '钉钉机器人绑定失败，请刷新绑定列表后重试。';
}
