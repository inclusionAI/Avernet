/**
 * The agent's capability YAML editor, split out of the agent card.
 *
 * It is the one place a manifest is written by hand, and it carries its own
 * decision — a blank document means "let the platform synthesize the persona"
 * — which the card around it does not need to know about.
 */
import { useState } from 'react';
import { CircleHelp } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Label } from '@/components/ui/Label';
import { YamlCodeEditor } from '@/pages/Workspace/components/Modals/YamlEditor';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { VerticalResizeHandle } from './VerticalResizeHandle';
import { MANIFEST_DOCS_URL } from '@/domain/agentswarm/manifest';
import { synthesizeManifest } from '@/domain/agentswarm/synthManifest';
import type { AgentDraft } from '@/domain/agentswarm/draft';

const EDITOR_DEFAULT_HEIGHT = 260;
const EDITOR_MIN_HEIGHT = 160;
const EDITOR_MAX_HEIGHT = 640;

/**
 * The agent's manifest.
 *
 * A blank manifest is not an error: the platform synthesizes an identity-only
 * document from `instructions`, so the blank state renders that document as a
 * read-only preview instead of an empty box. Writing one is an explicit opt-in.
 */
export function ManifestField({
  agent,
  synthesized,
  error,
  readOnly = false,
  onChange,
}: {
  agent: AgentDraft;
  synthesized: boolean;
  error?: string;
  /** A reference shows its definition's YAML; editing happens in 我的 Agent 库. */
  readOnly?: boolean;
  onChange: (patch: Partial<AgentDraft>) => void;
}) {
  const [editorHeight, setEditorHeight] = useState(EDITOR_DEFAULT_HEIGHT);
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1">
          <Label htmlFor={`compute-manifest-${agent.key}`}>能力配置 YAML</Label>
          {/* 语法与各类目的限制都在那份文档里；一个图标比在 440px 面板里
              重复一遍更好维护，也不会随平台演进过期。 */}
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <a
                  href={MANIFEST_DOCS_URL}
                  target="_blank"
                  rel="noreferrer"
                  aria-label="查看配置清单的完整语法"
                  className="inline-flex items-center text-muted-foreground hover:text-primary"
                >
                  <CircleHelp className="h-3.5 w-3.5" />
                </a>
              </TooltipTrigger>
              <TooltipContent>查看配置清单的完整语法</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </span>
        {readOnly ? null : synthesized ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() =>
              // Exactly the document the preview above shows — no comment header.
              // Anything extra would make the editable YAML differ from what the
              // platform actually generates, which is the thing this button is
              // meant to reveal.
              onChange({ config_manifest: synthesizeManifest(agent.instructions ?? '') })
            }
          >
            改为自定义 YAML
          </Button>
        ) : (
          <Button type="button" size="sm" variant="ghost" onClick={() => onChange({ config_manifest: '' })}>
            改为平台生成
          </Button>
        )}
      </div>

      {readOnly ? (
        <>
          <pre className="max-h-[280px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted p-3 font-mono text-xs leading-5">
            {(agent.config_manifest ?? '').trim() || synthesizeManifest(agent.instructions ?? '')}
          </pre>
          <p className="text-xs leading-5 text-muted-foreground">
            来自定义库，只读。要修改请到「我的 Agent 库」编辑该定义，或改名为新名称另存一份。
          </p>
        </>
      ) : synthesized ? (
        <>
          <pre className="max-h-[200px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted p-3 font-mono text-xs leading-5">
            {synthesizeManifest(agent.instructions ?? '')}
          </pre>
          <p className="text-xs leading-5 text-muted-foreground">
            未填写 YAML 时，平台按上方「指令」生成以上 SOUL.md；名称与角色不进入人设。
          </p>
        </>
      ) : (
        <>
          <YamlCodeEditor
            value={agent.config_manifest ?? ''}
            onChange={(manifest) => onChange({ config_manifest: manifest })}
            height={editorHeight}
          />
          {/* 清单可能很长，固定 200px 读不下；高度给用户自己调。 */}
          <VerticalResizeHandle
            height={editorHeight}
            onHeightChange={setEditorHeight}
            min={EDITOR_MIN_HEIGHT}
            max={EDITOR_MAX_HEIGHT}
            label="调整配置清单编辑器高度"
          />
          <p className="text-xs leading-5 text-muted-foreground">已填写 YAML 时原样提交，「指令」不再参与人设。</p>
        </>
      )}

      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}
