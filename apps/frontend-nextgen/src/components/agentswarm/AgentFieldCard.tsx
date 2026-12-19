import { Copy, Plus, Trash2 } from 'lucide-react';
import { ModelSelector } from './ModelSelector';
import { Button } from '@/components/ui/Button';
import { Label } from '@/components/ui/Label';

import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import { spawnName, type AgentDraft, type AgentRefDraft } from '@/domain/agentswarm/draft';
import {
  useBotSourceExport,
  useExpertSourceExport,
  type SourceDocument,
} from '@/hooks/useBotSourceExport';
import { AgentBasicFields } from './AgentBasicFields';
import { ManifestField } from './ManifestField';
import { isSynthesized, readManifestInstructions } from '@/domain/agentswarm/synthManifest';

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
  /** The tenant an export preview is read in. */
  tenant?: string;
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
  tenant = '',
  onDuplicate,
  onRemove,
  onAdd,
}: AgentEditorProps) {
  const activeRef = refs[Math.min(index, refs.length - 1)];
  // Hooks run before the empty-roster guard below: returning early first would
  // change the hook count between renders and crash when the last entry goes.
  //
  // The document this Bot will contribute. The picker already fetched it at
  // selection and the entry carries it in; the hook only fetches for an entry
  // that arrived without one, so the panel never races the picker.
  const embedded: SourceDocument | null =
    activeRef?.origin === 'bot'
      ? {
          document: activeRef.sourceDocument ?? '',
          warnings: activeRef.sourceDocumentWarnings ?? [],
        }
      : null;
  const sourceBotId = activeRef?.origin === 'bot' ? activeRef.sourceBotId ?? '' : '';
  const botExport = useBotSourceExport({
    sourceBotId,
    tenant,
    embedded,
  });
  const sourceExpertId = activeRef?.origin === 'expert' ? activeRef.sourceExpertId ?? '' : '';
  const expertExport = useExpertSourceExport({ sourceExpertId, embedded });
  // Both sources contribute a document to the same panel; only one can be
  // active on any entry, so the two are folded rather than switched on at
  // every read site below.
  const exportPreview = sourceExpertId ? expertExport.preview : botExport.preview;
  const exportError = sourceExpertId ? expertExport.error : botExport.error;

  // An empty roster is a reachable state: the last entry is removable, and the
  // submit refuses it until another agent is added. Render that state instead
  // of indexing into a list that no longer has a member.
  if (!activeRef) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 rounded-lg border border-dashed border-divider px-6 py-16 text-center">
        <p className="m-0 text-sm font-medium text-foreground">还没有执行 Agent</p>
        <p className="m-0 max-w-md text-xs leading-5 text-muted-foreground">
          「添加 Agent」可选择来源：从我的 Agent 库、我的 Bot、专家市场中挑一个，或直接空白创建。
        </p>
        {/* A shortcut for the blank path only, so it is named after what it
            does. It used to read 添加 Agent, identical to the roster header's
            source menu, which made two different actions look the same. */}
        <Button type="button" size="sm" onClick={onAdd}>
          <Plus className="mr-1 h-3.5 w-3.5" />
          空白创建
        </Button>
      </div>
    );
  }
  // Both kinds edit the same body shape; a new entry is editable, a library one
  // is a resolved reference so only its alias is writable here.
  const agent = activeRef.body;
  const readOnly = activeRef.origin === 'library';
  // A bot-sourced entry is not a body of its own: identity, capabilities and
  // model belong to the Bot it points at, so only name and role stay editable.
  const isBotSource = activeRef.origin === 'bot';
  const isExpertSource = activeRef.origin === 'expert';
  /** Both are external sources: the entry holds no document of its own. */
  const isExternalSource = isBotSource || isExpertSource;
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
              {/* The nav column is 180px wide, so these stay short: the full
                  source wording lives in the banner, which has the width for
                  it. 来自我的 Agent 库 truncated here to 来自我的 Agent…. */}
              <span className="truncate text-xs text-muted-foreground">
                {item.origin === 'new'
                  ? '新建 · 未保存'
                  : item.origin === 'bot'
                    ? `第 ${itemIndex + 1} 个 · 来自 Bot`
                    : item.origin === 'expert'
                      ? `第 ${itemIndex + 1} 个 · 来自专家`
                      : // A library entry, and any origin added later that this
                        // column has not been taught about: calling it the
                        // library was flatly wrong for an expert entry, so the
                        // fallback now says only what it knows.
                        `第 ${itemIndex + 1} 个 · 来自 Agent 库`}
              </span>
            </Button>
          );
        })}
        <Button type="button" size="sm" variant="ghost" onClick={onAdd}>
          <Plus className="mr-1 h-3.5 w-3.5" />
          空白创建
        </Button>
      </nav>

      <div className="min-w-0 space-y-4">
        {/* Say where this entry comes from: a library ref is resolved at run
            time, so editing its body here would silently do nothing. */}
        <p className="m-0 rounded-lg bg-muted/60 px-3 py-2 text-xs text-muted-foreground">
          {activeRef.origin === 'bot'
            ? `来自我的 Bot：提交时会导出该 Bot 的配置并快照到本次运行，之后修改 Bot 不影响本次运行。身份与能力沿用该 Bot，名称与角色只作用于本次运行。`
            : activeRef.origin === 'expert'
              ? `来自专家市场：提交时会导出该专家的身份定义并快照到本次运行，之后专家目录更新不影响本次运行。名称与角色只作用于本次运行。`
            : readOnly
              ? `来自我的 Agent 库：本次运行引用该定义，修改定义请到下方「我的 Agent 库」。这里只可改本次运行的名称。`
              : `新建 Agent：提交时会先保存到「我的 Agent 库」，再以定义引用提交。`}
        </p>
        <Tabs value={tab} onValueChange={(next) => onTabChange(next as AgentTab)}>
          <TabsList aria-label="编辑 Agent 内容">
            <TabsTrigger value="basic">基本信息</TabsTrigger>
            <TabsTrigger value="capabilities">身份与能力</TabsTrigger>
          </TabsList>

          <TabsContent value="basic" className="space-y-3 pt-4">
            <AgentBasicFields
              agent={agent}
              readOnly={readOnly}
              isExternalSource={isExternalSource}
              isExpert={isExpertSource}
              showErrors={showErrors}
              duplicateNames={duplicateNames}
              onNameBlur={onNameBlur}
              onChange={onChange}
            />
          </TabsContent>

          <TabsContent value="capabilities" className="space-y-4 pt-4">
            {readOnly || isExternalSource ? (
              // A reference is the stored definition: its model is that
              // definition's, so showing a picker would promise an edit that
              // does not belong here. Rename or remove the entry to change what
              // it points at. A bot-sourced entry is the same: the model comes
              // from the Bot's exported document.
              <div className="space-y-1.5">
                <Label>独立模型</Label>
                <p className="m-0 rounded-md bg-muted px-3 py-2 text-xs">
                  {agent.model ||
                    (isBotSource ? '沿用所选 Bot' : isExpertSource ? '沿用所选专家' : '跟随执行默认模型')}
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
            {isExpertSource && (
              <div className="space-y-1.5">
                <Label>来源专家</Label>
                <p className="m-0 rounded-md bg-muted px-3 py-2 text-xs">
                  {/* The expert's name, not its catalogue id. The id is the
                      addressing value, not what the operator picked — showing
                      it read as an unexplained slug. It seeds body.name at
                      selection, so that is the value to display; the id is the
                      fallback only for an entry that somehow lost one. */}
                  {activeRef.sourceExpertId
                    ? `${agent.name.trim() || activeRef.sourceExpertId}（提交时导出其配置）`
                    : '尚未选择来源专家，请移除后重新添加'}
                </p>
              </div>
            )}
            {activeRef.origin === 'bot' && (
              // The Bot was chosen in the add dialog, which is the one place a
              // picker belongs. A second dropdown here had no options to offer
              // — it was never a prop any caller supplied — so it rendered an
              // empty control beside a source that was already selected.
              // Changing the source means removing this entry and adding it
              // again, which also makes the re-export obvious.
              <div className="space-y-1.5">
                <Label>来源 Bot</Label>
                <p className="m-0 rounded-md bg-muted px-3 py-2 text-xs">
                  {activeRef.sourceBotId
                    ? `${activeRef.sourceBotId}（提交时导出其配置）`
                    : '尚未选择来源 Bot，请移除后重新添加'}
                </p>
              </div>
            )}
            <ManifestField
              agent={agent}
              synthesized={synthesized}
              error={manifestError}
              readOnly={readOnly || isExternalSource}
              source={isBotSource ? 'bot' : isExpertSource ? 'expert' : 'definition'}
              exportedDocument={
                isExternalSource
                  ? (exportPreview?.document ?? embedded?.document ?? undefined)
                  : undefined
              }
              exportError={isExternalSource ? exportError ?? undefined : undefined}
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