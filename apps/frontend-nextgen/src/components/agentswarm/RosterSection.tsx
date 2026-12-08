/**
 * Agent 定义: the roster, the add menu and the per-agent editor.
 *
 * Its state — which agent is open, which tab, whether the add menu or the
 * library picker is showing — is used by nothing else on the submit page, so it
 * lives here rather than being threaded through the form as props.
 */
import { useEffect, useState } from 'react';
import { ExternalLink, Plus } from 'lucide-react';
import { AgentEditor, type AgentTab } from './AgentFieldCard';
import { DefinitionPicker, type DefinitionSource } from './DefinitionPicker';
import { Button } from '@/components/ui/Button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/DropdownMenu';
import {
  autoReferenceByBodyName,
  createNewAgentRef,
  spawnName,
  type AgentRefDraft,
  type ComputeDraft,
  type DefinitionSnapshot,
  type DraftIssue,
} from '@/domain/agentswarm/draft';

export interface RosterSectionProps {
  draft: ComputeDraft;
  onChange: (draft: ComputeDraft) => void;
  showFieldErrors: boolean;
  duplicateNames: Set<string>;
  manifestIssue?: string;
  issueFor: (key: 'agents') => DraftIssue | undefined;
  onManageDefinitions?: () => void;
  onNameBlur?: () => void;
  tenant?: string;
  definitions: readonly DefinitionSnapshot[];
  /** An entry the page wants opened, e.g. the one a refused submit named. */
  focusAgent?: number | null;
  onFocusHandled?: () => void;
}

export function RosterSection({
  draft,
  onChange,
  showFieldErrors,
  duplicateNames,
  manifestIssue,
  issueFor,
  onManageDefinitions,
  onNameBlur,
  tenant,
  definitions,
  focusAgent = null,
  onFocusHandled,
}: RosterSectionProps) {
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerSource, setPickerSource] = useState<DefinitionSource>('library');
  const [selectedAgent, setSelectedAgent] = useState(0);
  const [agentTab, setAgentTab] = useState<AgentTab>('basic');

  useEffect(() => {
    if (focusAgent === null || focusAgent < 0) return;
    setSelectedAgent(focusAgent);
    setAgentTab('basic');
    onFocusHandled?.();
  }, [focusAgent, onFocusHandled]);

  const addRefs = (refs: AgentRefDraft[]) => {
    const taken = new Set(draft.refs.map((ref) => spawnName(ref)));
    const next = refs.map((ref) => {
      // A definition may be used twice, but the spawn names must differ.
      let alias = ref.alias.trim() || ref.body.name;
      let n = 2;
      while (taken.has(alias)) {
        alias = `${ref.body.name}_${n}`;
        n += 1;
      }
      taken.add(alias);
      return { ...ref, alias };
    });
    onChange({ ...draft, refs: [...draft.refs, ...next] });
  };

  return (
    <>
        <section className="space-y-3 border-t border-border pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Agent 定义 · {draft.refs.length}</h3>
            <div className="flex items-center gap-2">
              {/* PRD §3: one 添加 Agent menu offering 空白创建 / 我的 Agent 库 / 空间
                  Bot / 专家市场. The latter three open one shared picker, each
                  starting on its own source. All three are live: 专家市场 was a
                  disabled placeholder until the expert export landed, and
                  leaving this item disabled kept the picker tab unreachable. */}
              <DropdownMenu open={addMenuOpen} onOpenChange={setAddMenuOpen}>
                <DropdownMenuTrigger asChild>
                  <Button type="button" size="sm" variant="outline">
                    <Plus className="mr-1 h-3.5 w-3.5" />
                    添加 Agent
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent>
                  <DropdownMenuItem
                    onClick={() => {
                      setAddMenuOpen(false);
                      onChange({ ...draft, refs: [...draft.refs, createNewAgentRef()] });
                      setSelectedAgent(draft.refs.length);
                      setAgentTab('basic');
                    }}
                  >
                    空白创建
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onClick={() => {
                      setAddMenuOpen(false);
                      setPickerSource('library');
                      setPickerOpen(true);
                    }}
                  >
                    我的 Agent 库
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onClick={() => {
                      setAddMenuOpen(false);
                      setPickerSource('space');
                      setPickerOpen(true);
                    }}
                  >
                    我的 Bot
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onClick={() => {
                      setAddMenuOpen(false);
                      setPickerSource('market');
                      setPickerOpen(true);
                    }}
                  >
                    专家市场
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              {onManageDefinitions ? (
                <Button type="button" size="sm" variant="ghost" onClick={onManageDefinitions}>
                  <ExternalLink className="mr-1 h-3.5 w-3.5" />
                  管理 Agent 库
                </Button>
              ) : null}
            </div>
          </div>

          <p className="text-xs leading-5 text-muted-foreground">
            Agent 定义构成可用池，实际启动数由编排决定。空白新建的 Agent 会在提交时先保存到「我的 Agent 库」，再以定义引用提交。
          </p>

          <AgentEditor
            refs={draft.refs}
            index={Math.min(selectedAgent, draft.refs.length - 1)}
            tab={agentTab}
            onTabChange={setAgentTab}
            onSelect={setSelectedAgent}
            showErrors={showFieldErrors}
            duplicateNames={showFieldErrors ? duplicateNames : new Set()}
            manifestError={showFieldErrors ? manifestIssue : undefined}
            // Always removable. Keeping the last entry hostage made a wrong pick
            // irreversible without first adding another agent, and it was never
            // what kept the submit honest: an empty roster is refused by
            // `validateDraft` with 请至少定义一个执行 Agent.
            canRemove
            onNameBlur={onNameBlur}
            onChange={(patch) => {
              const current = draft.refs[Math.min(selectedAgent, draft.refs.length - 1)];
              if (!current) return;
              // Renaming a referenced entry detaches it: the user is no longer
              // pointing at the stored definition, so the entry becomes a new
              // one that saves under the new name instead of borrowing the old.
              const detach = patch.name !== undefined && current.origin === 'library';
              const updated = draft.refs.map((item) => {
                if (item.key !== current.key) return item;
                if (detach) {
                  return {
                    ...item,
                    origin: 'new' as const,
                    definitionId: '',
                    body: { ...item.body, ...patch },
                  };
                }
                // A bot entry's name IS its alias — that is what the submit
                // sends as the catalog name. Writing only `body.name` left the
                // alias on the source Bot's name, so the edit the operator saw
                // never reached the run.
                if (patch.name !== undefined && item.origin === 'bot') {
                  return {
                    ...item,
                    alias: patch.name,
                    body: { ...item.body, ...patch },
                  };
                }
                return { ...item, body: { ...item.body, ...patch } };
              });
              // Typing the name of an agent that already exists resolves this
              // entry to it, so the roster shows it as 来自我的 Agent 库 right away.
              onChange(autoReferenceByBodyName({ ...draft, refs: updated }, definitions));
            }}
            onDuplicate={() => {
              const current = draft.refs[Math.min(selectedAgent, draft.refs.length - 1)];
              if (!current) return;
              // A copy carries the source's body — for a library ref that is the
              // definition's content, so the copy shows what was duplicated.
              // Its spawn name is suffixed: two rows spawning as `hello_writer`
              // would be refused, and the copy is meant to run as its own agent.
              const copy = createNewAgentRef({ ...current.body });
              const taken = new Set(draft.refs.map((ref) => spawnName(ref)));
              const base = spawnName(current) || current.body.name.trim();
              let alias = base;
              let n = 2;
              while (taken.has(alias)) {
                alias = `${base}_${n}`;
                n += 1;
              }
              onChange(
                autoReferenceByBodyName(
                  { ...draft, refs: [...draft.refs, { ...copy, alias }] },
                  definitions,
                ),
              );
              setSelectedAgent(draft.refs.length);
              setAgentTab('basic');
            }}
            onRemove={() => {
              const index = Math.min(selectedAgent, draft.refs.length - 1);
              onChange({ ...draft, refs: draft.refs.filter((_, i) => i !== index) });
              // Select the neighbour that slides into place.
              setSelectedAgent(Math.max(0, index - 1));
            }}
            onAdd={() => {
              onChange({ ...draft, refs: [...draft.refs, createNewAgentRef()] });
              setSelectedAgent(draft.refs.length);
              setAgentTab('basic');
            }}
          />

          {showFieldErrors && issueFor('agents') ? (
            <p role="alert" className="text-xs text-destructive">
              {issueFor('agents')?.message}
            </p>
          ) : null}
        </section>

      <DefinitionPicker
        open={pickerOpen}
        tenant={tenant}
        initialSource={pickerSource}
        onOpenChange={setPickerOpen}
        onAdd={addRefs}
      />
    </>
  );
}
