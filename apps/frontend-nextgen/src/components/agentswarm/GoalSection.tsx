/**
 * 计算目标 and 填入示例任务.
 *
 * Two things happen here that are easy to get wrong, so they are kept together:
 * the goal is the only field the orchestrator plans from, and the example fills
 * the roster with names that may already exist — those become references rather
 * than new definitions, which means asking the gateway rather than the page of
 * definitions currently loaded.
 */
import { Label } from '@/components/ui/Label';
import { Button } from '@/components/ui/Button';
import { Textarea } from '@/components/ui/Textarea';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import {
  autoReferenceByBodyName,
  createNewAgentRef,
  type ComputeDraft,
  type DraftIssue,
} from '@/domain/agentswarm/draft';
import { AGENT_EXAMPLES } from '@/domain/agentswarm/examples';
import { listDefinitions } from '@/services/agentswarm/service';

export interface GoalSectionProps {
  draft: ComputeDraft;
  onChange: (draft: ComputeDraft) => void;
  tenant?: string;
  definitions: readonly Parameters<typeof autoReferenceByBodyName>[1][number][];
  showFieldErrors: boolean;
  issueFor: (key: 'goal') => DraftIssue | undefined;
}

/**
 * Resolves roster names against the whole library, not the page in hand.
 *
 * The library is paged, so a definition the user already saved could sit past
 * the loaded page and stay an unmatched blank entry — which collides at submit.
 * Each name is asked for by exactly that name; the gateway's filter is a LIKE, so
 * the answer is compared again here.
 */
async function referenceByNameRemotely(
  draft: ComputeDraft,
  tenant: string | undefined,
): Promise<ComputeDraft> {
  if (!tenant) return draft;
  const names = [...new Set(draft.refs.map((ref) => ref.body.name.trim()).filter(Boolean))];
  if (!names.length) return draft;
  try {
    const pages = await Promise.all(
      names.map((name) => listDefinitions(tenant, { name, page: 1, page_size: 1 })),
    );
    const found = pages.flatMap((page) => page.items ?? []);
    const exact = found.filter((item) => names.includes(item.name));
    return exact.length ? autoReferenceByBodyName(draft, exact) : draft;
  } catch {
    // A failed lookup leaves the roster as typed; submit re-checks.
    return draft;
  }
}

export function GoalSection({ draft, onChange, tenant, definitions, showFieldErrors, issueFor }: GoalSectionProps) {
  return (
        <section className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <Label htmlFor="compute-goal">
              计算目标 <span className="text-destructive">*</span>
            </Label>
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 shrink-0 px-2 text-[11px]"
                    onClick={() => {
                      const example = AGENT_EXAMPLES[0];
                      if (!example) return;
                      // A previous submit already saved these agents, so an agent
                      // whose name is in the library must become a reference again
                      // rather than a fresh blank entry that collides on submit.
                      const refs = example.agents.map((agent) =>
                        createNewAgentRef({ kind: 'bot', ...agent }),
                      );
                      const filled: ComputeDraft = { ...draft, goal: example.goal, refs };
                      onChange(autoReferenceByBodyName(filled, definitions));
                      // The list in hand is one page; a definition past it would
                      // stay a blank entry and collide at submit. Filling in is a
                      // data change, not a field event, so it has to ask itself.
                      void referenceByNameRemotely(filled, tenant).then((resolved) => {
                        if (resolved !== filled) onChange(resolved);
                      });
                    }}
                  >
                    填入示例任务
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{AGENT_EXAMPLES[0]?.summary ?? '载入一个可直接运行的示例'}</TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
          <Textarea
            id="compute-goal"
            rows={4}
            value={draft.goal}
            placeholder="描述批量计算任务、处理范围，以及最终希望得到的结果。"
            aria-invalid={(showFieldErrors && Boolean(issueFor('goal'))) || undefined}
            onChange={(event) => onChange({ ...draft, goal: event.target.value })}
          />
          {showFieldErrors && issueFor('goal') ? (
            <p role="alert" className="text-xs text-destructive">
              {issueFor('goal')?.message}
            </p>
          ) : (
            <p className="text-xs leading-5 text-muted-foreground">
              仅使用这里明确填写的目标和 Agent 定义，不自动继承当前聊天、附件，也不默认授予 Bot 自身能力。
            </p>
          )}
        </section>
  );
}
