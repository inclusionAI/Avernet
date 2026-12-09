import { Button } from '@/components/ui';
import { cn } from '@/utils/cn';

export type BotResourceSourceTab = 'session' | 'directory';

/**
 * 资源抽屉来源 Tab（openspec add-chat-drawer-bot-resource-tab）：
 * 「会话资源」（当前会话上传文件）与「Bot 资源目录」（Bot 工作区只读树）互斥切换。
 * 形态与面板下方类型筛选条同构（40px 节奏下划线 Tab，选中下划线随文字收敛 inset-x-2）；
 * Tab 栏是否渲染由宿主裁决（好友 Bot / 首拉 404 收起时不挂载，面板退回单视图）。
 */
export function ResourceSourceTabs({
  value,
  onChange,
}: {
  value: BotResourceSourceTab;
  onChange: (tab: BotResourceSourceTab) => void;
}) {
  const options: Array<{ value: BotResourceSourceTab; label: string }> = [
    { value: 'session', label: '会话资源' },
    { value: 'directory', label: 'Bot 资源目录' },
  ];
  return (
    <div role="tablist" aria-label="资源来源" className="flex h-8 shrink-0 items-end gap-2 border-b-[0.5px] border-zinc-300/40 pl-5">
      {options.map((option) => {
        const active = value === option.value;
        return (
          <Button
            key={option.value}
            type="button"
            variant="ghost"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(option.value)}
            className={cn(
              'relative h-8 shrink-0 justify-center rounded-none border-0 px-2 text-xs leading-[18px]',
              active ? 'font-medium text-zinc-800' : 'font-normal text-muted-foreground hover:bg-transparent',
            )}
          >
            {option.label}
            {active && (
              <span aria-hidden className="absolute inset-x-2 bottom-0 h-0.5 rounded-full bg-zinc-800" />
            )}
          </Button>
        );
      })}
    </div>
  );
}

export default ResourceSourceTabs;
