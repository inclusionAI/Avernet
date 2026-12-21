import { Button } from '@/components/ui';
import { MAX_BLOCK_HEIGHT } from '@/components/Workspace/CodeBlock';
import { ToolComponent } from '@tc-chat/ui/es/MarkdownRender/plugins/components';
import { cn } from '@/utils/cn';
import { ChevronRight, ChevronUp, CircleAlert, Cog, FileText, Globe, ListChecks, Pencil, SquareTerminal, Wrench, type LucideIcon } from 'lucide-react';
import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from 'react';
import {
  describeStep,
  groupToolSteps,
  kindOf,
  normalizeToolSteps,
  parseTotalSeconds,
  parseToolSteps,
  summarizeToolSteps,
  totalDuration,
  type ToolIconKey,
  type ToolStepView,
} from './toolStepsPresentation';

/** Mirror the SDK: collapse shortly after the last step finishes so the answer takes over. */
const COLLAPSE_DELAY_MS = 800;

const KIND_ICONS: Record<ToolIconKey, LucideIcon> = {
  terminal: SquareTerminal,
  file: FileText,
  edit: Pencil,
  cog: Cog,
  globe: Globe,
  tool: Wrench,
};

// Content-width rows like the desktop client: the chevron sits right after the text, not at the row edge.
const rowClass = 'h-auto justify-start gap-2 rounded-md px-1.5 py-0.5 text-[13px] font-normal text-foreground';
const detailClass =
  'mx-1 my-1 ml-7 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted px-3 py-2 font-mono text-xs leading-relaxed text-muted-foreground';

const StepDetail = ({ step }: { step: ToolStepView }) => (
  <div className={cn(detailClass, step.status === 'error' && 'bg-red-50 font-sans text-red-700')} style={{ maxHeight: MAX_BLOCK_HEIGHT }}>
    {step.duration !== undefined && <div>耗时 {step.duration} 秒</div>}
    {step.input && <div>输入：{step.input}</div>}
    {step.output && <div>输出：{step.output}</div>}
    {!step.input && !step.output && step.duration === undefined && <div>暂无详情</div>}
  </div>
);

const Chevron = ({ open }: { open: boolean }) => (
  <ChevronRight size={14} strokeWidth={1.75} aria-hidden="true" className={cn('shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')} />
);

const StepRow = ({ step }: { step: ToolStepView }) => {
  const [open, setOpen] = useState(false);
  const { text, target } = describeStep(step);
  const pending = step.status === 'running' || step.status === 'pending';
  const StepIcon = step.status === 'error' ? CircleAlert : KIND_ICONS[kindOf(step.tool).icon];
  return (
    <div>
      <Button
        type="button"
        variant="ghost"
        className={cn(rowClass, step.status === 'error' && 'text-red-600')}
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        {/* Icon and text share one flex-1 container; text-left overrides any inherited centering. */}
        <span className="flex items-center gap-2 text-left">
          <span aria-hidden="true" className={cn('flex w-4 shrink-0 justify-center text-muted-foreground', step.status === 'error' && 'text-red-600')}>
            {pending ? (
              <span className="inline-block size-3 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-primary" />
            ) : (
              <StepIcon size={14} strokeWidth={1.75} />
            )}
          </span>
          <span className="text-left">
            {text}
            {target && (
              <code className="ml-1 rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">{target}</code>
            )}
            {step.status === 'error' && <span> 失败</span>}
          </span>
        </span>
        <Chevron open={open} />
      </Button>
      {open && <StepDetail step={step} />}
    </div>
  );
};

const GroupHead = ({ icon, heading, open, onToggle, error }: { icon: ToolIconKey; heading: string; open: boolean; onToggle: () => void; error: boolean }) => {
  const GroupIcon = KIND_ICONS[icon];
  return (
    <Button
      type="button"
      variant="ghost"
      className={cn(rowClass, 'text-xs text-muted-foreground', error && 'text-red-600')}
      onClick={onToggle}
      aria-expanded={open}
    >
      <GroupIcon size={14} strokeWidth={1.75} className="shrink-0" />
      <span className="text-left">
        {heading}
        {error ? '，含失败步骤' : ''}
      </span>
      <ChevronRight size={14} strokeWidth={1.75} aria-hidden="true" className={cn('shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')} />
    </Button>
  );
};

const hasError = (steps: ToolStepView[]) => steps.some((step) => step.status === 'error');

interface ToolStepsListProps {
  steps: ToolStepView[];
  totalSeconds?: number;
}

/**
 * Layered steps view: summary → kind groups → one line per step. Finished steps fold on their own
 * shortly after the run ends; failures stay open; a manual toggle is always respected.
 */
function ToolStepsList({ steps, totalSeconds }: ToolStepsListProps) {
  const userToggled = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const [collapsed, setCollapsed] = useState<boolean>(() => !steps.some((s) => s.status === 'running' || s.status === 'error'));
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});

  const groups = groupToolSteps(steps);
  const summary = summarizeToolSteps(groups, totalSeconds);
  const running = summary.tone === 'running';
  const error = summary.tone === 'error';

  useEffect(() => {
    if (running) {
      if (!userToggled.current) setCollapsed(false);
      return;
    }
    if (error || userToggled.current) return;
    // Finished without failures: give the reader a moment, then fold the process away.
    timer.current = window.setTimeout(() => {
      // A click during the delay is the reader's choice and must not be overridden.
      if (!userToggled.current) setCollapsed(true);
    }, COLLAPSE_DELAY_MS);
    return () => {
      if (timer.current !== undefined) window.clearTimeout(timer.current);
    };
  }, [running, error]);

  useEffect(
    () => () => {
      if (timer.current !== undefined) window.clearTimeout(timer.current);
    },
    [],
  );

  const toggleAll = () => {
    userToggled.current = true;
    setCollapsed((value) => !value);
  };
  // Groups start open, so the first click must fold: negate the effective state, not the raw entry.
  const toggleGroup = (key: string) => setOpenGroups((value) => ({ ...value, [key]: !(value[key] ?? true) }));

  const summaryNode: ReactNode = (
    <Button
      type="button"
      variant="ghost"
      className={cn(rowClass, 'text-[13px] text-muted-foreground', error && 'text-red-600')}
      onClick={toggleAll}
      aria-expanded={!collapsed}
      disabled={running}
    >
      <ListChecks size={14} strokeWidth={1.75} aria-hidden="true" className="shrink-0 text-muted-foreground" />
      <span className={cn('text-left', error && 'font-medium')}>{summary.text}</span>
      {!running && <Chevron open={!collapsed} />}
    </Button>
  );

  return (
    <div className="my-1" data-testid="tool-steps-view">
      {summaryNode}
      {!collapsed && (
        // Same rule as the nested guide: the line runs through the centre of the summary row icon above it.
        <div className="ml-[13px] border-l border-border pl-3">
          {groups.map((group) => (
            <div key={group.key}>
              <GroupHead
                icon={group.icon}
                heading={group.heading}
                open={openGroups[group.key] ?? true}
                onToggle={() => toggleGroup(group.key)}
                error={hasError(group.steps)}
              />
              {openGroups[group.key] !== false && (
                // 13px puts the guide line through the centre of the parent group icon (6px padding + 7px half icon).
                <div className="mb-1 ml-[13px] border-l border-border pl-2">
                  {group.steps.map((step) => (
                    <StepRow key={step.id} step={step} />
                  ))}
                </div>
              )}
            </div>
          ))}
          <Button type="button" variant="ghost" className={cn(rowClass, 'mt-1 text-xs text-muted-foreground')} onClick={toggleAll}>
            收起详情 <ChevronUp size={14} strokeWidth={1.75} aria-hidden="true" />
          </Button>
        </div>
      )}
    </div>
  );
}

/**
 * Markdown `<tool>` tag path (inline legacy tags). Cards without step data keep the SDK rendering.
 */
export function ToolStepsView(props: Record<string, unknown>) {
  const steps = parseToolSteps(props);
  if (!steps) return <ToolComponent {...(props as unknown as ComponentProps<typeof ToolComponent>)} />;
  return <ToolStepsList steps={steps} totalSeconds={parseTotalSeconds(props['data-time'])} />;
}

interface ToolExecutionBlock {
  type: 'tool_execution';
  steps?: unknown[];
}

/**
 * Message block path: the SDK parser emits tool calls as `tool_execution` blocks that bypass
 * Markdown, so apps must override this renderer to change how the process is displayed.
 */
export function ToolStepsBlock({ block }: { block: ToolExecutionBlock }) {
  const steps = normalizeToolSteps(block.steps ?? []);
  if (steps.length === 0) return null;
  return <ToolStepsList steps={steps} totalSeconds={totalDuration(steps)} />;
}
