import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/Popover';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotEditorCli, BotEditorCliState, BotEditorMcp, BotEditorSkill } from '@/domain/botEditor';
import { cn } from '@/utils/cn';
import { Eye, FileCode2, FileText, Loader2, Plus, SquareTerminal, Trash2, UserRound } from 'lucide-react';
import { useState } from 'react';
import { CliDeliveryBadge } from './CliDeliveryBadge';

interface CapabilityMembersProps {
  kind: 'skill' | 'mcp' | 'cli';
  items: Array<BotEditorSkill | BotEditorMcp | BotEditorCli>;
  editable: boolean;
  title?: string;
  cliStates?: ReadonlyMap<string, BotEditorCliState>;
  cliIdentity?: 'fixed-owner' | 'service';
  onRetryCli?: (code: string) => void;
  excludeCli?: boolean;
  /** 调试对话同屏时为 true：成员卡片退回单列；调试区收起后恢复多列断点 */
  compact?: boolean;
  identities?: Record<string, 'caller' | 'owner'>;
  identityEditable?: boolean;
  identityDisabledReason?: string;
  updatingIdentityId?: string;
  onIdentity?: (id: string, identity: 'caller' | 'owner') => Promise<void>;
  onAdd?: () => void;
  onRemove?: (id: string) => Promise<void>;
  onDetail?: (id: string, name: string) => void;
}

function sourceBadge(item: BotEditorSkill | BotEditorMcp | BotEditorCli) {
  if (!('source' in item) || !item.source) return null;
  const source = item.source;
  if (source === 'teamclaw-market' || source === 'skillcenter-market' || source === 'market') {
    return (
      <Badge tone="success" className="rounded-sm px-1 py-0 text-[10px] leading-4">
        市场
      </Badge>
    );
  }
  if (source === 'workshop') {
    return (
      <Badge tone="primary" className="rounded-sm px-1 py-0 text-[10px] leading-4">
        空间
      </Badge>
    );
  }
  return (
    <Badge tone="primary" className="rounded-sm px-1 py-0 text-[10px] leading-4">
      本地
    </Badge>
  );
}

export function CapabilityMembers({
  kind,
  items,
  editable,
  title,
  cliStates,
  cliIdentity,
  onRetryCli,
  excludeCli,
  compact,
  identities = {},
  onIdentity,
  identityEditable = false,
  identityDisabledReason,
  updatingIdentityId,
  onAdd,
  onRemove,
  onDetail,
}: CapabilityMembersProps) {
  const [removingId, setRemovingId] = useState<string>();
  const resourceLabel = kind === 'skill' ? 'Skill' : kind === 'mcp' ? 'MCP' : 'CLI';
  return (
    <div>
      <div className="mb-2 flex h-5 items-center justify-between">
        <span className="text-[13px] font-medium text-foreground">{title ?? `${resourceLabel}s`}</span>
        {onAdd ? (
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-0 text-muted-foreground hover:bg-transparent"
            disabled={!editable}
            leftIcon={<Plus className="size-3" />}
            aria-label={kind === 'cli' ? '添加 CLI' : undefined}
            onClick={onAdd}
          >
            添加
          </Button>
        ) : null}
      </div>
      {items.length ? (
        // 稿面(artboard-047):成员卡片为 40px 行、1px #EEEEEE(=--divider) 发丝描边、r8、无阴影。
        // 调试对话同屏(compact)时通栏单列;调试区收起后恢复 md 2 列 / xl 3 列(对齐 RoutinePanel)。
        <div className={cn('grid grid-cols-1 gap-2', !compact && 'md:grid-cols-2 xl:grid-cols-3')}>
          {items.map((item) => {
            const id = 'serverCode' in item ? item.serverCode : 'code' in item ? item.code : item.id;
            const state = kind === 'cli' ? cliStates?.get(id) : undefined;
            const identity = state?.identity ?? identities[id] ?? 'owner';
            const showIdentity =
              kind === 'mcp' ||
              (kind === 'cli' &&
                cliIdentity === 'service' &&
                !state?.legacyRuntime &&
                Boolean(state?.desired ?? state?.isDefault));
            const retryable = !state?.legacyRuntime && (state?.status === 'failed' || state?.status === 'cancelled');
            const command = 'code' in item ? item.command || state?.command : undefined;
            return (
              <div
                key={id}
                className={cn(
                  'group flex min-w-0 items-center gap-2 rounded-lg border border-divider bg-card px-4 transition-colors hover:bg-muted/40',
                  kind === 'cli' ? 'min-h-10 py-2' : 'h-10',
                )}
              >
                {kind === 'skill' ? (
                  <FileText className="size-4 shrink-0 text-success" />
                ) : kind === 'mcp' ? (
                  <FileCode2 className="size-4 shrink-0 text-purple" />
                ) : (
                  <SquareTerminal className="size-4 shrink-0 text-primary" />
                )}
                {kind === 'cli' ? (
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="break-all text-sm text-foreground">{item.name}</span>
                      <CliDeliveryBadge state={state} />
                      {showIdentity && <Badge tone="outline">{identity === 'caller' ? 'Caller' : 'Owner'}</Badge>}
                    </div>
                    {command && <code className="block break-all text-xs text-muted-foreground">{command}</code>}
                    {retryable && state?.lastError && (
                      <p className="m-0 break-words text-xs text-destructive">{state.lastError}</p>
                    )}
                  </div>
                ) : (
                  <span className="min-w-0 flex-1 truncate text-sm text-foreground">{item.name}</span>
                )}
                {'version' in item && item.version ? (
                  <Badge tone="outline" className="rounded-sm px-1 py-0 text-[10px] leading-4">
                    {item.version}
                  </Badge>
                ) : null}
                {sourceBadge(item)}
                {kind === 'skill' && onDetail ? (
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-5 shrink-0 p-0 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                    aria-label={`查看${item.name}详情`}
                    leftIcon={<Eye className="size-3.5" />}
                    onClick={() => onDetail(id, item.name)}
                  />
                ) : null}
                {showIdentity && identityEditable && editable ? (
                  <Popover>
                    <PopoverTrigger asChild>
                      <Button
                        variant="ghost"
                        disabled={!editable || !identityEditable || updatingIdentityId === id}
                        aria-label={`修改${item.name}调用身份`}
                        size="icon"
                        className="size-5 shrink-0 p-0 text-muted-foreground hover:bg-transparent"
                        leftIcon={
                          updatingIdentityId === id ? (
                            <Loader2 className="size-3.5 animate-spin" />
                          ) : (
                            <UserRound className="size-3.5" />
                          )
                        }
                      />
                    </PopoverTrigger>
                    <PopoverContent align="end" className="w-72 space-y-2 p-2">
                      <p className="m-0 px-2 py-1 text-xs text-muted-foreground">
                        选择该 {resourceLabel} 执行时使用的身份。修改仅作用于当前草稿。
                      </p>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-auto w-full items-start justify-start py-2 text-left"
                        leftIcon={<UserRound className="mt-0.5 size-3.5" />}
                        disabled={identity === 'owner' || updatingIdentityId === id}
                        onClick={() => void onIdentity?.(id, 'owner')}
                      >
                        <span>
                          <span className="block">Owner 模式</span>
                          <span className="block font-normal text-muted-foreground">使用 Bot 所有者身份调用</span>
                        </span>
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-auto w-full items-start justify-start py-2 text-left"
                        leftIcon={<UserRound className="mt-0.5 size-3.5" />}
                        disabled={identity === 'caller' || updatingIdentityId === id}
                        onClick={() => void onIdentity?.(id, 'caller')}
                      >
                        <span>
                          <span className="block">Caller 模式</span>
                          <span className="block font-normal text-muted-foreground">使用当前对话用户身份调用</span>
                        </span>
                      </Button>
                    </PopoverContent>
                  </Popover>
                ) : showIdentity || cliIdentity === 'fixed-owner' ? (
                  <TooltipProvider delayDuration={0}>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span data-testid={`${kind}-identity-disabled-${id}`} className="inline-flex" tabIndex={0}>
                          <Button
                            variant="ghost"
                            size="icon"
                            className="size-5 shrink-0 p-0 text-muted-foreground hover:bg-transparent"
                            disabled
                            aria-label={`${item.name}访问方式不可切换`}
                            leftIcon={<UserRound className="size-3.5" />}
                          />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent>
                        {cliIdentity === 'fixed-owner'
                          ? '个人 Bot 固定使用 Owner 模式，不支持切换 CLI 访问方式'
                          : identityDisabledReason || `当前 Bot 不支持切换 ${resourceLabel} 访问方式`}
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                ) : null}
                {retryable && onRetryCli && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={!editable}
                    aria-label={`重试${item.name}`}
                    onClick={() => onRetryCli(id)}
                  >
                    重试
                  </Button>
                )}
                {onRemove ? (
                  <ConfirmDialog
                    title={`确认${excludeCli ? '排除' : '移除'}该 ${resourceLabel}？`}
                    description={`${excludeCli ? '排除' : '移除'}「${item.name}」后，当前能力集将不再使用该能力。`}
                    confirmText={excludeCli ? '确认排除' : '确认移除'}
                    confirmVariant="destructive"
                    disabled={!editable || Boolean(removingId)}
                    onConfirm={async () => {
                      setRemovingId(id);
                      try {
                        await onRemove?.(id);
                      } finally {
                        setRemovingId(undefined);
                      }
                    }}
                  >
                    <Button
                      variant="ghost"
                      size="icon"
                      className="size-5 shrink-0 p-0 text-destructive opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                      aria-label={`${excludeCli ? '排除' : '移除'}${item.name}`}
                      leftIcon={
                        removingId === id ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <Trash2 className="size-3.5" />
                        )
                      }
                    />
                  </ConfirmDialog>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="flex h-[104px] flex-col items-center justify-center rounded-xl bg-muted/30 text-xs text-muted-foreground">
          <FileText className="mb-2 size-7 text-muted-foreground/40" aria-hidden />
          暂无数据
        </div>
      )}
    </div>
  );
}
