import { BotGeneralConfigDialog } from '@/components/CollaborationPrivacy/BotGeneralConfigDialog';
import { BotRegistrationDialog } from '@/components/Workspace/IdentitySelector/BotRegistrationDialog';
import { BotDisplayAvatar } from '@/components/Workspace/BotDisplayAvatar';
import { CopyableBotId } from '@/components/Common/CopyableBotId';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { DataTable, type DataTableColumn } from '@/components/ui/DataTable';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Skeleton } from '@/components/ui/Skeleton';
import { useExternalBots } from '@/hooks/useExternalBots';
import { externalBotToGeneralConfig, type ExternalBotDomain } from '@/services/externalBots/externalBotService';
import { PlugZap, RefreshCw, Search, Settings2 } from 'lucide-react';
import { useMemo, useState } from 'react';

function statusTone(bot: ExternalBotDomain): 'success' | 'warning' | 'neutral' {
  if (bot.status === 'online' && bot.reachability === 'reachable') return 'success';
  if (bot.status === 'online') return 'warning';
  return 'neutral';
}

function statusLabel(bot: ExternalBotDomain): string {
  if (bot.status === 'online' && bot.reachability === 'reachable') return '在线';
  if (bot.status === 'online') return '不可达';
  if (bot.status === 'hidden') return '已隐藏';
  return '离线';
}

export function ExternalBotPanel({ active }: { active: boolean }) {
  const externalBots = useExternalBots(active);
  const [keyword, setKeyword] = useState('');
  const [registrationOpen, setRegistrationOpen] = useState(false);
  const [configBot, setConfigBot] = useState<ExternalBotDomain>();
  const visibleItems = useMemo(() => {
    const normalized = keyword.trim().toLowerCase();
    if (!normalized) return externalBots.items;
    return externalBots.items.filter(
      (bot) => bot.name.toLowerCase().includes(normalized) || bot.id.toLowerCase().includes(normalized),
    );
  }, [externalBots.items, keyword]);
  const columns = useMemo<DataTableColumn<ExternalBotDomain>[]>(
    () => [
      {
        id: 'name',
        header: 'Bot 名称',
        width: 'w-[260px]',
        cell: (bot) => (
          <div className="flex min-w-0 items-center gap-3">
            <BotDisplayAvatar botId={bot.id} name={bot.name} avatarUrl={bot.avatarUrl} size={32} />
            <span className="truncate font-medium text-foreground">{bot.name}</span>
          </div>
        ),
      },
      {
        id: 'id',
        header: 'Bot ID',
        width: 'w-[300px]',
        cell: (bot) => (
          <span className="flex min-w-0 items-center gap-1">
            <CopyableBotId
              text={bot.id}
              textClassName="min-w-0 truncate font-mono text-xs text-muted-foreground"
            />
          </span>
        ),
      },
      {
        id: 'description',
        header: '描述',
        cell: (bot) => <span className="block truncate text-xs text-muted-foreground">{bot.description || '—'}</span>,
      },
      {
        id: 'status',
        header: '状态',
        width: 'w-[96px]',
        cell: (bot) => <Badge tone={statusTone(bot)}>{statusLabel(bot)}</Badge>,
      },
      {
        id: 'actions',
        header: '操作',
        width: 'w-[144px]',
        align: 'end',
        cell: (bot) => (
          <Button
            variant="ghost"
            size="sm"
            className="whitespace-nowrap"
            leftIcon={<Settings2 className="size-3.5 shrink-0" aria-hidden />}
            onClick={() => setConfigBot(bot)}
          >
            公开设置
          </Button>
        ),
      },
    ],
    [],
  );

  if (externalBots.loading)
    return (
      <div aria-label="外部 Bot 管理" className="overflow-hidden rounded-[10px] bg-card">
        <Skeleton.Card />
      </div>
    );
  if (externalBots.error)
    return (
      <div aria-label="外部 Bot 管理" className="rounded-[10px] bg-muted/40">
        <Empty
          title="外部 Bot 列表加载失败"
          description={externalBots.error}
          action={
            <Button
              variant="secondary"
              leftIcon={<RefreshCw className="size-4" />}
              onClick={() => void externalBots.retry()}
            >
              重试
            </Button>
          }
        />
      </div>
    );

  return (
    <section className="space-y-4" aria-label="外部 Bot 管理">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative w-full max-w-sm">
          <Search
            aria-hidden
            className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            value={keyword}
            className="pl-9"
            placeholder="搜索外部 Bot 名称或 ID"
            aria-label="搜索外部 Bot"
            onChange={(event) => setKeyword(event.target.value)}
          />
        </div>
        <Button leftIcon={<PlugZap className="size-4" aria-hidden />} onClick={() => setRegistrationOpen(true)}>
          接入外部 Bot
        </Button>
      </div>
      {visibleItems.length ? (
        <div className="overflow-hidden rounded-[10px] bg-card">
          <DataTable columns={columns} rows={visibleItems} getRowKey={(bot) => bot.id} ariaLabel="外部 Bot 列表" rowHeight="h-18" />
        </div>
      ) : (
        <div className="rounded-[10px] bg-muted/40">
          <Empty
            title={keyword ? '没有符合条件的外部 Bot' : '暂无已接入的外部 Bot'}
            description={keyword ? '尝试更换搜索关键词。' : '接入后，可在此查看并管理 Bot 的协作配置。'}
            action={keyword ? undefined : <Button onClick={() => setRegistrationOpen(true)}>接入外部 Bot</Button>}
          />
        </div>
      )}
      <BotRegistrationDialog
        open={registrationOpen}
        onClose={() => {
          setRegistrationOpen(false);
          void externalBots.retry();
        }}
      />
      {configBot ? (
        <BotGeneralConfigDialog
          bot={externalBotToGeneralConfig(configBot)}
          isExternalBot
          externalBotAccessRelation={configBot.accessRelation}
          onClose={() => setConfigBot(undefined)}
        />
      ) : null}
    </section>
  );
}
