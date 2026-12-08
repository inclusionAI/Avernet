import { useEffect, useMemo, useState } from 'react';
import { Modal, ModalContent, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Segmented } from '@/components/ui/Segmented';
import { createLibraryAgentRef, createBotSourceRef, createExpertSourceRef, type AgentRefDraft } from '@/domain/agentswarm/draft';
import { useExpertExports } from '@/hooks/useExpertExports';
import type { ExpertSummary } from '@/domain/expertMarket';
import { exportedDocument } from '@/domain/agentswarm/botExport';
import { useBotExports } from '@/hooks/useBotExports';
import { useDefinitions } from '@/hooks/useDefinitions';
import { useSpaceBots } from '@/hooks/useSpaceBots';
import { useWorkspaceStore } from '@/stores/workspaceStore';

import { BOTS_PER_PAGE, MyBotsBody } from './MyBotsBody';
import { ExpertMarketBody } from './ExpertMarketBody';
import { LibraryBody } from './LibraryBody';
import { PickerFooter } from './PickerFooter';

/** PRD §3: the three pickers share one modal, chosen by a source tab. */
export type DefinitionSource = 'library' | 'space' | 'market';

/** What the modal is called for each source. */
const TITLES: Record<DefinitionSource, string> = {
  library: '我的 Agent 库',
  space: '我的 Bot',
  market: '专家市场',
};

const SOURCES: Array<{ value: DefinitionSource; label: string; enabled: boolean; note?: string }> = [
  { value: 'library', label: '我的 Agent 库', enabled: true },
  // A space Bot is an existing Bot the caller owns but assigned to a business
  // space; adding one makes the roster agent run that Bot's configuration.
  { value: 'space', label: '我的 Bot', enabled: true },
  { value: 'market', label: '专家市场', enabled: true },
];

/**
 * Picks definitions from the stored library into the roster.
 *
 * Multi-select is the point: the roster is a pool, and several definitions are
 * usually added at once. The same definition may be picked more than once —
 * the caller assigns distinct aliases, which is what the gateway requires.
 */
export function DefinitionPicker({
  open,
  tenant,
  initialSource = 'library',
  onOpenChange,
  onAdd,
}: {
  open: boolean;
  tenant: string | undefined;
  /** Which source the modal opens on; the user can switch between them. */
  initialSource?: DefinitionSource;
  onOpenChange: (open: boolean) => void;
  onAdd: (refs: AgentRefDraft[]) => void;
}) {
  // Seeded from `initialSource` and re-seeded whenever the modal opens: useState
  // reads its argument once, so after the first open as 我的 Agent 库 every later
  // open asked for 我的 Bot was ignored and the library came back.
  const [source, setSource] = useState<DefinitionSource>(initialSource);
  useEffect(() => {
    if (open) setSource(initialSource);
  }, [open, initialSource]);
  // The caller whose Bots are listed. The library's `tenant` is the run's
  // tenancy; a Bot list is scoped to a person, so the two are not the same id.
  const activeIdentityId = useWorkspaceStore((state) => state.activeIdentityId ?? null);
  const spaceBots = useSpaceBots(activeIdentityId, source === 'space');
  const [botPage, setBotPage] = useState(1);
  const botPageCount = Math.max(1, Math.ceil(spaceBots.bots.length / BOTS_PER_PAGE));
  // A reload can shrink the list under the current page; fall back rather than
  // rendering an empty page with a pager that claims one exists.
  useEffect(() => {
    if (botPage > botPageCount) setBotPage(botPageCount);
  }, [botPage, botPageCount]);
  /**
   * The export preview per selected Bot, taken the moment it is ticked. The add
   * hands it to the roster entry, so the card's YAML panel renders what was
   * already fetched and fires no request of its own.
   */
  const { exports, requestExport } = useBotExports(tenant);
  /** The export preview per selected expert — the expert counterpart of the Bot
   * map above, kept separate because the two are addressed by different ids. */
  const { exports: expertExports, requestExport: requestExpertExport } = useExpertExports();
  const [expertPage, setExpertPage] = useState(1);
  /** The expert rows currently on screen, so a tick's bare id can be turned
   * back into the expert it names when the roster entry is built. */
  const [expertRows, setExpertRows] = useState<ExpertSummary[]>([]);
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<string[]>([]);
  const { definitions, total, loading, error } = useDefinitions(tenant, {
    keyword, page,
  });

  const byId = useMemo(
    () => new Map(definitions.map((definition) => [definition.definition_id, definition])),
    [definitions],
  );

  const toggle = (definitionId: string) =>
    setSelected((current) =>
      current.includes(definitionId)
        ? current.filter((id) => id !== definitionId)
        : [...current, definitionId],
    );

  /**
   * Which selected Bot entries can actually be added: one whose export is still
   * loading or has failed says so on its row, and the add does not pretend it
   * will work. A failure means the gateway would refuse it at submit, so it is
   * not offered as if valid.
   */
  const blockingBot = spaceBots.bots.find((bot) => {
    const state = exports[bot.realBotId || bot.botId];
    if (!selected.includes(bot.realBotId || bot.botId)) return false;
    return !state || state.status === 'loading' || state.status === 'error';
  });

  /** The expert counterpart: a selected expert whose export is not in hand. */
  const blockingExpert = selected.find((id) => {
    const state = expertExports[id];
    return !state || state.status === 'loading' || state.status === 'error';
  });

  const confirm = () => {
    if (source === 'market') {
      // Same rule as a Bot: only an expert whose export is already in hand is
      // added, because a failed export means the gateway would refuse the submit.
      const byExpertId = new Map(expertRows.map((row) => [row.expert_id, row]));
      const experts = selected
        .map((id) => ({ row: byExpertId.get(id), document: exportedDocument(expertExports[id]) }))
        .filter(
          (entry): entry is { row: ExpertSummary; document: { document: string; warnings: string[] } } =>
            Boolean(entry.row && entry.document),
        )
        .map(({ row, document }) => createExpertSourceRef(row, document));
      if (experts.length) onAdd(experts);
      setSelected([]);
      onOpenChange(false);
      return;
    }
    const refs =
      source === 'space'
        ? spaceBots.bots
            .filter((bot) => selected.includes(bot.realBotId || bot.botId))
            // Only a Bot whose export is already in hand is added; the row
            // states why the rest are not.
            .map((bot) => ({ bot, document: exportedDocument(exports[bot.realBotId || bot.botId]) }))
            .filter((entry) => entry.document)
            .map(({ bot, document }) => createBotSourceRef(bot, document))
        : selected
            .map((id) => byId.get(id))
            .filter((definition): definition is NonNullable<typeof definition> => Boolean(definition))
            .map((definition) => createLibraryAgentRef(definition));
    if (refs.length) onAdd(refs);
    setSelected([]);
    onOpenChange(false);
  };

  const blockedReason =
    source === 'space' && blockingBot
      ? '所勾选 Bot 的配置尚未导出成功，不能添加'
      : source === 'market' && blockingExpert
        ? '所勾选专家的配置尚未导出成功，不能添加'
        : '';

  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      {/* Wide enough for a name, a role and its page: at `md` the rows wrapped
          onto three lines each and the list read as a column of fragments. */}
      <ModalContent size="lg">
        <ModalHeader>
          {/* The title names the source that is actually on: the modal is one
              surface with three catalogues behind it, and a fixed heading said
              "library" while a different list was on screen. */}
          <ModalTitle>{TITLES[source]}</ModalTitle>
        </ModalHeader>
        <div className="flex flex-col gap-3">
          <Segmented
            aria-label="定义来源"
            value={source}
            onChange={(next) => {
              setSource(next as DefinitionSource);
              setSelected([]);
              setKeyword('');
            }}
            options={SOURCES.map((item) => ({
              label: item.label,
              value: item.value,
              // Segmented disables a tab through this, not through a boolean:
              // passing only `label`/`value` left the unimplemented sources
              // clickable, and switching to one still showed the library.
              disabledReason: item.enabled ? undefined : item.note,
            }))}
          />

          {source === 'market' ? (
            <ExpertMarketBody
              exports={expertExports}
              selected={selected}
              page={expertPage}
              onPageChange={setExpertPage}
              onLoaded={setExpertRows}
              onToggle={(expertId, checking) => {
                // Fetch on tick, exactly as the Bot source does: the export has
                // to be in hand before the row may be added.
                if (checking) requestExpertExport(expertId);
                setSelected((current) =>
                  current.includes(expertId)
                    ? current.filter((id) => id !== expertId)
                    : [...current, expertId],
                );
              }}
            />
          ) : null}

          {source === 'space' ? (
            <MyBotsBody
              spaceBots={spaceBots}
              exports={exports}
              selected={selected}
              page={botPage}
              onPageChange={setBotPage}
              onToggle={(botId, checking) => {
                if (checking) requestExport(botId);
                setSelected((current) =>
                  current.includes(botId)
                    ? current.filter((id) => id !== botId)
                    : [...current, botId],
                );
              }}
            />
          ) : null}

          {source === 'library' ? (
            <LibraryBody
              definitions={definitions}
              total={total}
              loading={loading}
              error={error}
              keyword={keyword}
              page={page}
              onKeywordChange={(next) => {
                setKeyword(next);
                setPage(1);
              }}
              onPageChange={setPage}
              selected={selected}
              onToggle={toggle}
            />
          ) : null}
        </div>
        <PickerFooter
          count={selected.length}
          disabled={!selected.length}
          blockedReason={blockedReason || undefined}
          onCancel={() => onOpenChange(false)}
          onConfirm={confirm}
        />
      </ModalContent>
    </Modal>
  );
}