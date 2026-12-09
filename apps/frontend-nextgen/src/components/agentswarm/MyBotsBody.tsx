/**
 * 我的 Bot: the Bots the caller owns, one row each, as the add dialog lists them.
 *
 * A Bot contributes no body of its own — it is exported at submit — so the row
 * carries what decides the pick (space, lifecycle) and the state of the export
 * taken when it was ticked. The library tab has no such state, so this body is
 * rendered only when the 我的 Bot source is on.
 */
import { Badge } from '@/components/ui/Badge';
import { Checkbox } from '@/components/ui/Checkbox';
import { Empty } from '@/components/ui/Empty';
import { Pagination } from '@/components/ui/Pagination';
import type { BotExportMap } from '@/domain/agentswarm/botExport';
import type { UseSpaceBotsResult } from '@/hooks/useSpaceBots';
import { isSelectableSpaceBot } from '@/hooks/useSpaceBots';

import { TruncatedText } from './TruncatedText';

export const BOTS_PER_PAGE = 10;

export function MyBotsBody({
  spaceBots,
  exports,
  selected,
  page,
  onPageChange,
  onToggle,
}: {
  spaceBots: UseSpaceBotsResult;
  exports: BotExportMap;
  selected: string[];
  page: number;
  onPageChange: (page: number) => void;
  /** Tick or untick a row; the caller starts its export on the tick. */
  onToggle: (botId: string, checking: boolean) => void;
}) {
  const pageItems = spaceBots.bots.slice((page - 1) * BOTS_PER_PAGE, page * BOTS_PER_PAGE);

  return (
    <>
      {spaceBots.error ? (
        <p role="alert" className="m-0 text-xs text-destructive">
          {spaceBots.error}
        </p>
      ) : null}
      {!spaceBots.loading && !spaceBots.bots.length ? (
        <div className="flex h-96 items-center justify-center">
          <Empty
            title="没有可选的我的 Bot"
            description="我的 Bot 是你名下的 Bot（个人或业务空间均可）。只有 openclaw 引擎且状态为 ACTIVE 的 Bot 可以作为 Agent 依据。"
          />
        </div>
      ) : (
        <ul className="m-0 grid h-96 list-none grid-cols-1 content-start gap-2 overflow-y-auto p-0 sm:grid-cols-2">
          {pageItems.map((bot) => {
            const key = bot.realBotId || bot.botId;
            const selectable = isSelectableSpaceBot(bot);
            const checked = selected.includes(key);
            const exported = exports[key];
            return (
              <li key={key}>
                <label
                  className={[
                    'flex h-full items-center gap-2.5 rounded-lg border px-3 py-2.5 transition-colors',
                    selectable ? 'cursor-pointer' : 'cursor-not-allowed opacity-60',
                    checked
                      ? 'border-primary bg-primary/5'
                      : selectable
                        ? 'border-divider hover:border-border hover:bg-accent'
                        : 'border-divider',
                  ].join(' ')}
                >
                  <Checkbox
                    className="shrink-0"
                    checked={checked}
                    disabled={!selectable}
                    onCheckedChange={() => onToggle(key, !checked)}
                    aria-label={`选择我的 Bot ${bot.displayName || key}`}
                  />
                  <span className="flex min-w-0 flex-1 flex-col gap-1">
                    <TruncatedText
                      text={bot.displayName || key}
                      className="truncate text-sm font-medium text-foreground"
                    />
                    <span className="flex flex-wrap items-center gap-1">
                      <Badge tone="primary">{bot.spaceName || '业务空间'}</Badge>
                      <Badge tone={bot.status === 'ACTIVE' ? 'outline' : 'neutral'}>
                        {bot.status || '未知状态'}
                      </Badge>
                      {exported?.status === 'loading' ? (
                        <Badge tone="neutral">正在导出配置…</Badge>
                      ) : null}
                      {exported?.status === 'ok' ? (
                        <Badge tone="purple">已获取配置</Badge>
                      ) : null}
                      {exported?.status === 'error' ? (
                        <span role="alert" className="text-xs text-destructive">
                          配置无法导出：{exported.message}
                        </span>
                      ) : null}
                    </span>
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      )}
      {!spaceBots.loading && spaceBots.bots.length > 0 ? (
        <Pagination
          current={page}
          pageSize={BOTS_PER_PAGE}
          total={spaceBots.bots.length}
          onChange={onPageChange}
          layout="between"
        />
      ) : null}
    </>
  );
}