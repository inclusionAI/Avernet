import type { ReactNode } from 'react';
import { useState } from 'react';
import { Button } from '@/components/ui/Button';
import { useDefinitions } from '@/hooks/useDefinitions';
import { RosterSection } from './RosterSection';
import { GoalSection } from './GoalSection';
import { RunSettingsColumn } from './RunSettingsColumn';
import {
  spawnName,
  validateDraft,
  type ComputeDraft,
  type DraftIssue,
} from '@/domain/agentswarm/draft';
import type { IdentityOption } from '@/domain/agentswarm/identityOptions';


export interface ComputeConfigFormProps {
  draft: ComputeDraft;
  onChange: (draft: ComputeDraft) => void;
  identityOptions: IdentityOption[];
  /** The execution Bot's model catalogue; absent falls back to the static list. */
  models?: readonly string[];
  modelsHint?: string;
  identityLoading?: boolean;
  identityError?: string | null;
  submitting?: boolean;
  /** Issues from a refused submit, shown alongside local validation. */
  submitIssues?: DraftIssue[];
  /** Scopes the definition library; absent leaves the picker unusable. */
  tenant?: string;
  /** Navigate to the definition library page; owned by the page, not the form. */
  onManageDefinitions?: () => void;
  /**
   * Called when an agent's name field loses focus: the moment a name is
   * finished, and the right time to ask whether the library already has it.
   */
  onNameBlur?: () => void;
  /**
   * A refusal that belongs beside the submit action — currently a definition
   * name that already exists — rendered by the caller where the user is looking.
   */
  collisionNotice?: ReactNode;
  onSubmit: () => void;
}

/**
 * The configuration a user confirms before a run is submitted.
 *
 * Structure follows the PRD: goal, then the Agent definitions (each a collapsed
 * `<details>` whose summary reads "name · role"), then the execution limits and
 * the run-level identity source. Errors are shown at the field that owns them,
 * not only in the footer.
 */
export function ComputeConfigForm({
  draft,
  onChange,
  identityOptions,
  models,
  modelsHint,
  identityLoading = false,
  identityError = null,
  submitting = false,
  submitIssues = [],
  tenant,
  onManageDefinitions,
  onNameBlur,
  collisionNotice,
  onSubmit,
}: ComputeConfigFormProps) {
  const [touched, setTouched] = useState(false);
  // Set when a refused submit points at a specific entry; the roster owns which
  // agent is open, so the page hands it the index instead of driving its state.
  const [focusAgent, setFocusAgent] = useState<number | null>(null);
  // The library is read here as well as in the picker: a typed name has to be
  // matchable the moment it is entered, not only when the modal opens.
  const { definitions } = useDefinitions(tenant);
  const issues = [...validateDraft(draft), ...submitIssues];
  const issueFor = (field: DraftIssue['field']) => issues.find((issue) => issue.field === field);
  // Only a roster that provisions Bots needs an execution-permission Bot; an
  // llm-only run has none, so the control would be a dead affordance.
  // An empty roster counts as Bot-relevant: the operator picks that identity
  // before adding agents, and every agent they can add today is bot-kind. Keying
  // this strictly off the current refs hid the picker on a fresh run.
  const botRelevant =
    draft.refs.length === 0 || draft.refs.some((ref) => ref.body.kind === 'bot');
  // Field errors appear once the user has tried to submit, so an untouched form
  // is not a wall of red.
  const showFieldErrors = touched || submitIssues.length > 0;

  const spawnNames = draft.refs.map((ref) => spawnName(ref));
  const duplicateNames = new Set(
    spawnNames.filter((name, index, all) => name && all.indexOf(name) !== index),
  );
  // The manifest editor's own issue. Not `issueFor('agents')`: that is the
  // roster's field, and reusing it printed every roster problem on the YAML
  // panel as well as under the roster.
  const manifestIssue = issueFor('manifest')?.message;
  // A submit-level refusal has no field to sit under, so the footer is its
  // only home. Every field issue already renders beside its own field; echoing
  // the first one here printed the same sentence twice.
  const footerIssue = issueFor('submit');
  // 提交前检查 counts entries that can actually be submitted: a name and a role.
  const rosterSize = draft.refs.length;
  const readyCount = draft.refs.filter((ref) => ref.body.name.trim() && ref.body.role.trim()).length;

  return (
    <form
      className="flex min-h-0 flex-1 flex-col"
      onSubmit={(event) => {
        event.preventDefault();
        setTouched(true);
        if (issues.length > 0) {
          // PRD §7: locate the first entry whose name/role is missing or whose
          // spawn name repeats, select it, and switch to 基本信息.
          const offender = draft.refs.findIndex(
            (ref, index) =>
              !ref.body.name.trim() ||
              !ref.body.role.trim() ||
              draft.refs.some(
                (other, otherIndex) => otherIndex < index && spawnName(other) === spawnName(ref),
              ),
          );
          if (offender >= 0) setFocusAgent(offender);
          return;
        }
        onSubmit();
      }}
    >
      {/* PRD §7: full-width config. The form is the main column; 运行设置 sits
          beside it and stays reachable while the form scrolls. */}
      {/* The roster column needs room for a card's name, role and three
          selects on one line; at a flat 320px the settings column took a third
          of a 1024px viewport and the form's own controls wrapped. It now grows
          with the viewport and only holds at 320 from xl up. */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-6 overflow-y-auto px-5 py-4 xl:grid-cols-[minmax(0,1fr)_minmax(280px,360px)]">
        {/* One grid cell holding both left-hand sections: the grid has exactly
            two columns, so a third child would have wrapped into the settings
            column's row and pushed the layout apart. */}
        <fieldset disabled={submitting} className="m-0 min-h-0 min-w-0 space-y-6 border-0 p-0">
          <GoalSection
            draft={draft}
            onChange={onChange}
            tenant={tenant}
            definitions={definitions}
            showFieldErrors={showFieldErrors}
            issueFor={issueFor}
          />

          <RosterSection
            draft={draft}
            onChange={onChange}
            showFieldErrors={showFieldErrors}
            duplicateNames={duplicateNames}
            manifestIssue={manifestIssue}
            issueFor={issueFor}
            onManageDefinitions={onManageDefinitions}
            onNameBlur={onNameBlur}
            tenant={tenant}
            definitions={definitions}
            focusAgent={focusAgent}
            onFocusHandled={() => setFocusAgent(null)}
          />
        </fieldset>

        <RunSettingsColumn
          draft={draft}
          onChange={onChange}
          identityOptions={identityOptions}
          identityLoading={identityLoading}
          identityError={identityError}
          models={models}
          modelsHint={modelsHint}
          showFieldErrors={showFieldErrors}
          issueFor={issueFor}
          botRelevant={botRelevant}
          rosterSize={rosterSize}
          readyCount={readyCount}
        />
      </div>

      <footer className="flex shrink-0 flex-wrap items-end justify-between gap-4 border-t border-border bg-card px-5 py-4">
        <div className="min-w-0 flex-1 space-y-2">
          {showFieldErrors && footerIssue ? (
            <p role="alert" className="m-0 text-sm text-destructive">
              {footerIssue.message}
            </p>
          ) : null}
          {/* A collision belongs next to the action it blocks, not at the top of
              a long form the user has already scrolled past. */}
          {collisionNotice}
        </div>
        {/* Never disable on validation failure: the user has to be able to retry
            after fixing a field, and after a gateway refusal. An empty roster is
            not a failure of that kind — there is nothing to fix in place — so the
            label says what is missing instead of offering a submit that would be
            refused by the handler below it. */}
        <Button type="submit" disabled={submitting}>
          {submitting
            ? '正在提交…'
            : draft.refs.length === 0
              ? '请先添加 Agent'
              : '提交计算任务'}
        </Button>
      </footer>

    </form>
  );
}