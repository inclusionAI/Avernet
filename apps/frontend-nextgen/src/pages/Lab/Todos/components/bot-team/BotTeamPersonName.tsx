import { userProfileUrl } from '@/utils/userProfileLink';

interface BotTeamPersonNameProps {
  /** 持久化在 Bot team 上的工号，用于跳转员工信息页。 */
  workNo?: string;
  /** 后端解析出的花名；为空时降级展示工号。 */
  nickname?: string;
}

/**
 * 小队列表/详情中的创建人、更新人展示。
 *
 * 优先展示花名，无花名时降级展示工号；两者都有时，姓名可点击跳转员工信息页
 * （AC-4）。链接为纯前端导航，不改变工号字段本身。
 */
export function BotTeamPersonName({ workNo, nickname }: BotTeamPersonNameProps) {
  const displayName = (nickname ?? '').trim() || (workNo ?? '').trim();
  if (!displayName) return <span className="text-xs text-muted-foreground">—</span>;

  const href = userProfileUrl(workNo);
  if (!href) {
    return <span className="block truncate text-xs text-muted-foreground">{displayName}</span>;
  }
  return (
    <a
      className="block truncate text-xs text-muted-foreground hover:text-primary hover:underline"
      href={href}
      target="_blank"
      rel="noreferrer"
      title={`查看 ${displayName} 的员工信息`}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {displayName}
    </a>
  );
}
