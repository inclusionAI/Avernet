/**
 * 基本信息: the name, role and instructions every roster entry carries.
 *
 * A library reference is read-only except for its alias; a bot-sourced entry
 * also freezes 指令, because the Bot's own document supplies it and editing it
 * here would promise a change the submit ignores.
 */
import { Input } from '@/components/ui/Input';
import { Label } from '@/components/ui/Label';
import { Textarea } from '@/components/ui/Textarea';
import type { AgentDraft } from '@/domain/agentswarm/draft';
import { syncManifestInstructions } from '@/domain/agentswarm/synthManifest';

export function AgentBasicFields({
  agent,
  readOnly,
  isExternalSource,
  isExpert,
  showErrors,
  duplicateNames,
  onNameBlur,
  onChange,
}: {
  agent: AgentDraft;
  readOnly: boolean;
  /** A Bot or an expert: the entry's body lives in that source, not here. */
  isExternalSource: boolean;
  /** Names the source in the read-only hint; false means a Bot. */
  isExpert: boolean;
  showErrors: boolean;
  duplicateNames: Set<string>;
  onNameBlur?: () => void;
  onChange: (patch: Partial<AgentDraft>) => void;
}) {
  const nameInvalid = showErrors && !agent.name.trim();
  const roleInvalid = showErrors && !agent.role.trim();

  return (
    <>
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
        {/* Every origin's role reaches the catalog, and the orchestrator
            reads it there: it is advertised to the model, matched when a
            handoff resolves, and shown as the active persona. What it
            does NOT do is enter the persona text itself. */}
        <p className="text-xs leading-5 text-muted-foreground">
          一句话职能描述；不进入人设，但编排器据此理解并指派这个 Agent。
        </p>
      </div>

      <div className="space-y-1.5">
        <Label htmlFor={`compute-instructions-${agent.key}`}>指令</Label>
        <Textarea
          id={`compute-instructions-${agent.key}`}
          // A bot-sourced entry keeps only name and role: instructions are
          // the Bot's own (they become part of its exported document), so
          // editing them here would promise a change the submit ignores.
          disabled={readOnly || isExternalSource}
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
          {isExpert
            ? '指令来源所选专家，这里只读。要改行为请换一个专家。'
            : isExternalSource
              ? '指令来源所选 Bot，这里只读。要改行为请修改该 Bot，或换一个 Bot。'
              : '具体行为要求，等同 YAML 中 SOUL.md 的 content；两处改任一处都会同步。'}
        </p>
      </div>
    </>
  );
}