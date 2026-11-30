import { Copy, Plus, Trash2 } from 'lucide-react';
import { ModelSelector } from './ModelSelector';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Label } from '@/components/ui/Label';

import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import { Textarea } from '@/components/ui/Textarea';
import { spawnName, type AgentDraft, type AgentRefDraft } from '@/domain/agentswarm/draft';
import { ManifestField } from './ManifestField';
import {
  isSynthesized,
  readManifestInstructions,
  syncManifestInstructions,
} from '@/domain/agentswarm/synthManifest';

/** The manifest editor opens at a readable height and can be dragged taller. */

/** PRD §7: the middle column edits one agent under two tabs. */
export type AgentTab = 'basic' | 'capabilities';

/** Props of the agent editor: the roster plus the handlers the page owns. */
interface AgentEditorProps {
  /** The roster: library refs and not-yet-saved new entries alike. */
  refs: AgentRefDraft[];
  index: number;
  tab: AgentTab;
  onTabChange: (tab: AgentTab) => void;
  /** Selecting an agent in the left nav. */
  onSelect: (index: number) => void;
  /** Whether validation messages should be shown yet. */
  showErrors: boolean;
  /** Names already used by another agent in the draft. */
  duplicateNames: Set<string>;
  /** The manifest error message, when this agent's manifest is the offender. */
  manifestError?: string;
  canRemove: boolean;
  /** Fires when the name field loses focus, so the page can check the library. */
  onNameBlur?: () => void;
  onChange: (patch: Partial<AgentDraft>) => void;
  onDuplicate: () => void;
  onRemove: () => void;
  onAdd: () => void;
}

/**
 * Agent definitions, as PRD §7 lays them out: the left nav switches agents, the
 * middle column edits the selected one under 基本信息 and 身份与能力.
 *
 * The nav and the editor share one row so the list stays reachable while a long
 * editor scrolls — on narrow screens they stack.
 */
export function AgentEditor({
  refs,
  index,
  tab,
  onTabChange,
  onSelect,
  showErrors,
  duplicateNames,
  manifestError,
  canRemove,
  onNameBlur,
  onChange,
  onDuplicate,
  onRemove,
  onAdd,
}: AgentEditorProps) {
  const activeRef = refs[Math.min(index, refs.length - 1)];
  // Both kinds edit the same body shape; a new entry is editable, a library one
  // is a resolved reference so only its alias is writable here.
  const agent = activeRef.body;
  const readOnly = activeRef.origin === 'library';
  const nameInvalid = showErrors && !agent.name.trim();
  const roleInvalid = showErrors && !agent.role.trim();
  const synthesized = isSynthesized(agent.config_manifest);

  return (
    <div className="grid min-w-0 gap-5 lg:grid-cols-[180px_minmax(0,1fr)]">
      <nav
        aria-label="执行 Agent 定义"
        className="flex min-w-0 flex-col gap-1 border-b border-border pb-4 lg:border-b-0 lg:border-r lg:pb-0 lg:pr-4 lg:sticky lg:top-0 lg:self-start lg:max-h-[60vh] lg:overflow-y-auto"
      >
        {refs.map((item, itemIndex) => {
          const selected = itemIndex === index;
          return (
            <Button
              key={item.key}
              type="button"
              variant="ghost"
              onClick={() => onSelect(itemIndex)}
              aria-current={selected ? 'true' : undefined}
              className={[
                'h-auto w-full flex-col items-stretch gap-0.5 rounded-lg px-2.5 py-2 text-left',
                selected ? 'bg-primary/5 text-foreground' : 'hover:bg-accent',
              ].join(' ')}
            >
              <span className="truncate text-sm font-medium">
                {spawnName(item) || `Agent ${itemIndex + 1}`}
              </span>
              <span className="truncate text-xs text-muted-foreground">
                {item.origin === 'new' ? '新建 · 未保存' : `第 ${itemIndex + 1} 个 · 来自定义库`}
              </span>
            </Button>
          );
        })}
        <Button type="button" size="sm" variant="ghost" onClick={onAdd}>
          <Plus className="mr-1 h-3.5 w-3.5" />
          空白新建
        </Button>
      </nav>

      <div className="min-w-0 space-y-4">
        {/* Say where this entry comes from: a library ref is resolved at run
            time, so editing its body here would silently do nothing. */}
        <p className="m-0 rounded-lg bg-muted/60 px-3 py-2 text-xs text-muted-foreground">
          {readOnly
            ? `来自定义库：本次运行引用该定义，修改定义请到下方「我的 Agent 库」。这里只可改本次运行的名称。`
            : `新建 Agent：提交时会先保存到「我的 Agent 库」，再以定义引用提交。`}
        </p>
        <Tabs value={tab} onValueChange={(next) => onTabChange(next as AgentTab)}>
          <TabsList aria-label="编辑 Agent 内容">
            <TabsTrigger value="basic">基本信息</TabsTrigger>
            <TabsTrigger value="capabilities">身份与能力</TabsTrigger>
          </TabsList>

          <TabsContent value="basic" className="space-y-3 pt-4">
            <div className="space-y-1.5">
              <Label htmlFor={`compute-name-${agent.key}`}>
                名称 <span className="text-destructive">*</span>
              </Label>
              <Input
                id={`compute-name-${agent.key}`}
                value={agent.name}
                placeholder="例如：greeter_bot"
                // Always editable: renaming a referenced entry detaches it, so
                // the user can fork a stored definition under a new name.

                aria-invalid={nameInvalid || duplicateNames.has(agent.name.trim()) || undefined}
                onChange={(event) => onChange({ name: event.target.value })}
                onBlur={onNameBlur}
              />
              <p className="text-xs leading-5 text-muted-foreground">
                {readOnly
                  ? '改名为新名称即脱离该定义，成为可编辑的新建 Agent；原名会继续引用定义库中的定义。'
                  : '标识符风格，运行内唯一；不进入人设。'}
              </p>
              {showErrors && duplicateNames.has(agent.name.trim()) ? (
                <p role="alert" className="text-xs text-destructive">
                  同次运行的 Agent 名称不能重复
                </p>
              ) : null}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor={`compute-role-${agent.key}`}>
                角色 <span className="text-destructive">*</span>
              </Label>
              <Input
                id={`compute-role-${agent.key}`}
                value={agent.role}
                placeholder="例如：负责竞品动态调研"
                disabled={readOnly}
                aria-invalid={roleInvalid || undefined}
                onChange={(event) => onChange({ role: event.target.value })}
              />
              <p className="text-xs leading-5 text-muted-foreground">一句话职能描述；不进入人设。</p>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor={`compute-instructions-${agent.key}`}>指令</Label>
              <Textarea
                id={`compute-instructions-${agent.key}`}
                disabled={readOnly}
                value={agent.instructions ?? ''}
                placeholder="例如：梳理本季度主要竞品的功能更新，只输出结构化要点。"
                onChange={(event) => {
                  // 指令 and the YAML's SOUL.md content are the same text, so the
                  // manifest follows this edit — carrying mcp/skills untouched.
                  const instructions = event.target.value;
                  onChange({
                    instructions,
                    config_manifest: syncManifestInstructions(agent.config_manifest, instructions),
                  });
                }}
              />
              <p className="text-xs leading-5 text-muted-foreground">
                具体行为要求，等同 YAML 中 SOUL.md 的 content；两处改任一处都会同步。
              </p>
            </div>
          </TabsContent>

          <TabsContent value="capabilities" className="space-y-4 pt-4">
            {readOnly ? (
              // A reference is the stored definition: its model is that
              // definition's, so showing a picker would promise an edit that
              // does not belong here. Rename or remove the entry to change what
              // it points at.
              <div className="space-y-1.5">
                <Label>独立模型</Label>
                <p className="m-0 rounded-md bg-muted px-3 py-2 text-xs">
                  {agent.model || '跟随执行默认模型'}
                </p>
              </div>
            ) : (
              <ModelSelector
                label="独立模型"
                inheritLabel="跟随执行默认模型"
                value={agent.model ?? null}
                onChange={(model) => onChange({ model })}
              />
            )}
            <ManifestField
              agent={agent}
              synthesized={synthesized}
              error={manifestError}
              readOnly={readOnly}
              onChange={(patch) => {
                // Editing the YAML's SOUL.md writes the same text back to 指令, so
                // the two fields never disagree about the persona.
                const nextManifest = patch.config_manifest;
                if (nextManifest === undefined) {
                  onChange(patch);
                  return;
                }
                const mirrored = readManifestInstructions(nextManifest);
                onChange(mirrored === null ? patch : { ...patch, instructions: mirrored });
              }}
            />
          </TabsContent>
        </Tabs>

        <div className="flex gap-2">
          <Button type="button" size="sm" variant="ghost" onClick={onDuplicate}>
            <Copy className="mr-1 h-3.5 w-3.5" />
            复制
          </Button>
          <Button type="button" size="sm" variant="ghost" disabled={!canRemove} onClick={onRemove}>
            <Trash2 className="mr-1 h-3.5 w-3.5" />
            移除
          </Button>
        </div>
      </div>
    </div>
  );
}