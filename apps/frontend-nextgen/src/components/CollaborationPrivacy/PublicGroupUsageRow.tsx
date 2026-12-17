/**
 * Owner 单开关「允许在公开群中使用」（spec §3）。
 *
 * 只读取独立 Policy 资源；开关直接展示 GET/PATCH 返回的布尔值，不根据可见性、
 * 范围或审批状态推断。首次 GET 完成前不渲染开关；读取失败只禁用本行并提供重试
 * （重试只发 GET），其他分区不受影响。
 */
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Switch } from '@/components/ui/Switch';
import { useBotPolicy } from '@/hooks/useBotPolicy';
import { useState } from 'react';

const enableNotice =
  '开启后，包含该 Bot 的群可以设为公开，其他人也可能通过公开群使用它。即使 Bot 仅部分可见或不可见，这项授权仍然有效。好友审批和私聊权限不变。';
const disableNotice =
  '关闭后，即使 Bot 已公开，也不能再凭公开身份加入新的公开群。已加入的公开群仍可使用它，包括创建新会话。';

export interface PublicGroupUsageRowProps {
  /** 完整 BCS Bot ID：平台为 `compositeBotId(bot.id, bot.entityId)`，外部为原始 `bot.id`。 */
  botId: string;
  disabled: boolean;
}

export function PublicGroupUsageRow({ botId, disabled }: PublicGroupUsageRowProps) {
  const { value, busy, failed, reload, save } = useBotPolicy(botId);
  const [next, setNext] = useState<boolean>();
  return (
    <div className="py-3">
      <div className="flex items-start justify-between gap-4">
        <span className="text-sm font-medium text-foreground">允许在公开群中使用</span>
        <div className="flex shrink-0 items-center gap-2">
          {value !== undefined && (
            <Switch
              aria-label="允许在公开群中使用"
              checked={value}
              loading={busy}
              disabled={disabled || failed || busy}
              onCheckedChange={setNext}
            />
          )}
          {failed && (
            <Button disabled={busy} onClick={reload}>
              重新加载授权
            </Button>
          )}
        </div>
      </div>
      <ConfirmDialog
        open={next !== undefined}
        title={next ? '确认开启？' : '确认关闭？'}
        loading={busy}
        description={next ? enableNotice : disableNotice}
        onCancel={() => setNext(undefined)}
        onConfirm={async () => {
          try {
            if (next !== undefined) await save(next);
          } finally {
            setNext(undefined);
          }
        }}
      />
    </div>
  );
}
