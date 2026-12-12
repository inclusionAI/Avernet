import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Empty } from '@/components/ui/Empty';
import { Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Spin } from '@/components/ui/Spin';
import { useBotBcnChannels } from '@/hooks/useBotBcnChannels';
import type { BcnBotBindingDto } from '@/services/botWorkshop/botBcnChannelService';
import { Copy, Plus, RefreshCw } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { ChannelFormModal } from './ChannelFormModal';

const createdAt = (value: string | number | null) => {
  if (value === null) return '—';
  const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { hour12: false });
};
const modeLabel = (binding: BcnBotBindingDto) =>
  binding.config.send_mode?.mode === 'streaming_card' ? '流式卡片' : '普通消息';
const statuses: Record<string, string> = {
  active: '已启用',
  disabled: '已停用',
  unbound: '尚未绑定',
  binding_missing: '绑定已不存在',
};
const statusLabel = (status: string) => statuses[status] || status || '—';

export function BcnChannelPanel({ botId, ownerId, editable }: { botId: string; ownerId: string; editable: boolean }) {
  const query = useBotBcnChannels(botId, ownerId);
  const [creating, setCreating] = useState(false);
  const [selected, setSelected] = useState<BcnBotBindingDto>();
  const copyCallback = async () => {
    try {
      await navigator.clipboard.writeText(query.data?.callback_url ?? '');
      toast.success('回调地址已复制');
    } catch {
      toast.error('复制失败，请手动复制回调地址');
    }
  };
  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h3 className="m-0 text-sm font-semibold">钉钉机器人绑定 ({query.data?.items.length ?? 0})</h3>
          <p className="m-0 mt-1 break-all font-mono text-xs text-muted-foreground">{query.data?.target_id}</p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="ghost"
            size="sm"
            disabled={query.loading || query.pending}
            leftIcon={<RefreshCw className="size-4" />}
            onClick={() => void query.reload()}
          >
            刷新
          </Button>
          <Button
            size="sm"
            disabled={!editable || query.loading || query.pending || Boolean(query.error)}
            leftIcon={<Plus className="size-4" />}
            onClick={() => setCreating(true)}
          >
            新建配置
          </Button>
        </div>
      </div>
      {query.data?.callback_url ? (
        <div className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-4">
          <p className="m-0 text-sm font-medium">蚂蚁钉回调配置</p>
          <p className="m-0 text-xs text-muted-foreground">请在蚂蚁钉开放平台绑定以下回调地址。</p>
          <div className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-background px-3 py-2">
            <code className="min-w-0 flex-1 break-all text-xs">{query.data.callback_url}</code>
            <Button variant="ghost" size="icon" aria-label="复制回调地址" onClick={() => void copyCallback()}>
              <Copy className="size-4" />
            </Button>
          </div>
        </div>
      ) : null}
      {query.loading ? (
        <Spin tip="加载 BCN 渠道…" />
      ) : query.error ? (
        <Empty
          title="BCN 渠道加载失败"
          description={query.error}
          action={<Button onClick={() => void query.reload()}>重试</Button>}
        />
      ) : query.data?.items.length ? (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full min-w-[780px] text-left text-xs">
            <thead className="border-b border-divider bg-muted text-muted-foreground">
              <tr>
                {['钉钉机器人 ID', 'BCN Bot ID', '环境', '发送模式', '状态', '创建时间', '操作'].map((label) => (
                  <th key={label} className="px-3 py-3 font-medium">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {query.data.items.map((binding) => (
                <tr key={binding.id} className="border-b border-divider last:border-b-0">
                  <td className="max-w-52 break-all px-3 py-3 text-primary">
                    <Button
                      variant="ghost"
                      className="h-auto whitespace-normal break-all p-0 text-left text-primary"
                      onClick={() => setSelected(binding)}
                    >
                      {binding.config.robot_code || binding.account_ref}
                    </Button>
                  </td>
                  <td className="max-w-64 break-all px-3 py-3 font-mono">{binding.target_id}</td>
                  <td className="px-3 py-3">
                    <Badge tone="neutral">{binding.env || '—'}</Badge>
                  </td>
                  <td className="whitespace-nowrap px-3 py-3">{modeLabel(binding)}</td>
                  <td className="whitespace-nowrap px-3 py-3">
                    <Badge tone={binding.status === 'active' ? 'success' : 'neutral'}>
                      {statusLabel(binding.status)}
                    </Badge>
                  </td>
                  <td className="px-3 py-3">{createdAt(binding.created_at)}</td>
                  <td className="px-3 py-3">
                    <div className="flex gap-1">
                      <Button variant="ghost" size="sm" onClick={() => setSelected(binding)}>
                        查看
                      </Button>
                      {editable ? (
                        <ConfirmDialog
                          title="删除渠道绑定"
                          description="删除后该钉钉机器人将不再通过此绑定转发消息，不会删除 Bot。"
                          confirmVariant="destructive"
                          disabled={query.pending}
                          onConfirm={() => query.remove(binding.id)}
                        >
                          <Button variant="ghost" size="sm" className="text-destructive" disabled={query.pending}>
                            删除
                          </Button>
                        </ConfirmDialog>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty
          title="暂无机器人绑定"
          description={editable ? '点击“新建配置”创建 BCN 渠道绑定。' : '当前 Bot 暂无 BCN 渠道绑定。'}
        />
      )}
      <ChannelFormModal
        open={creating && editable}
        bindingMode="bcn_gateway"
        onOpenChange={setCreating}
        onSubmit={query.create}
      />
      <Modal
        open={Boolean(selected)}
        onOpenChange={(open) => {
          if (!open) setSelected(undefined);
        }}
      >
        <ModalContent size="lg">
          <ModalHeader>
            <ModalTitle>查看钉钉机器人绑定</ModalTitle>
          </ModalHeader>
          {selected ? (
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-5 gap-y-4 text-sm">
              {[
                ['Robot Code', selected.config.robot_code || selected.account_ref],
                ['app_key', selected.config.client_id || '—'],
                ['app_secret', '已隐藏'],
                ['BCN Bot ID', selected.target_id],
                ['环境', selected.env],
                ['发送模式', modeLabel(selected)],
                ['透传钉钉发送人身份', selected.config.forward_sender_identity ? '开启' : '关闭'],
                ['仅输出最终消息', selected.config.final_display === 'final_only' ? '开启' : '关闭'],
                ...(selected.config.send_mode?.mode === 'streaming_card'
                  ? [['卡片 templateId', selected.config.send_mode.card_template_id || '—']]
                  : []),
                ['创建时间', createdAt(selected.created_at)],
              ].map(([label, value]) => (
                <div key={label} className="contents">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="m-0 break-all">{value}</dd>
                </div>
              ))}
            </dl>
          ) : null}
          <ModalFooter>
            <Button variant="secondary" onClick={() => setSelected(undefined)}>
              关闭
            </Button>
            {editable && selected ? (
              <ConfirmDialog
                title="删除渠道绑定"
                description="确认解绑此钉钉机器人？"
                confirmVariant="destructive"
                disabled={query.pending}
                onConfirm={async () => {
                  await query.remove(selected.id);
                  setSelected(undefined);
                }}
              >
                <Button variant="destructive" disabled={query.pending}>
                  删除绑定
                </Button>
              </ConfirmDialog>
            ) : null}
          </ModalFooter>
        </ModalContent>
      </Modal>
    </section>
  );
}
