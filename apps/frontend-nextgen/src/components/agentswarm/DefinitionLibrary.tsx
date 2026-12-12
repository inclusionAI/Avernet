import { Plus } from 'lucide-react';
import { useSearchParams } from '@umijs/max';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { notifyError, notifySuccess } from '@/components/ui/notify';
import { DefinitionCardList } from './DefinitionCardList';
import { DefinitionEditorDialog } from './DefinitionEditorDialog';
import type { DefinitionForm } from './definitionForm';
import { saveDefinition } from './definitionSave';
import { Pagination } from '@/components/ui/Pagination';
import { useBotModelCatalog } from './useBotModelCatalog';
import { getCapabilities } from '@/capabilities';
import { useOwnedBots } from '@/pages/Workspace/hooks/useOwnedBots';
import { synthesizeManifest } from '@/domain/agentswarm/synthManifest';
import { useDefinitions } from '@/hooks/useDefinitions';
import { deleteDefinition } from '@/services/agentswarm/service';
import type { DefinitionDTO } from '@/services/agentswarm/types';



/**
 * The YAML a new definition opens with: the document shape, with an empty
 * persona.
 *
 * The template used to carry a canned persona paragraph. That read as content
 * the user had written, so a definition created without touching the YAML
 * shipped an agent whose SOUL.md was boilerplate rather than its own 指令. An
 * empty `content` says the same thing the platform's own synthesizer would:
 * there is a persona document, and nothing in it yet.
 */
const BLANK_MANIFEST = [
  'schema_version: 1',
  'manifest:',
  '  identity:',
  '    - type: SOUL.md',
  '      content: ""',
  '',
].join('\n');

const EMPTY_FORM: DefinitionForm = {
  name: '',
  role: '',
  instructions: '',
  model: null,
  manifestDocument: BLANK_MANIFEST,
  manifestPristine: BLANK_MANIFEST,
};

/**
 * The library creates bot agents only. `llm` exists for the API and its tests —
 * this surface has no entry point for it, so the kind is pinned here rather
 * than offered as a choice the UI cannot meaningfully present.
 */
/**
 * The stored definition library: create, revise and retire reusable Agents.
 *
 * A revision writes a new version rather than overwriting, so editing sends the
 * `definition_row_id` that was read; the gateway refuses a stale one with 409
 * instead of silently clobbering a concurrent edit.
 */
export function DefinitionLibrary({ tenant }: { tenant: string }) {
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  // Nine to a page: the grid is three columns, so 9 fills it exactly instead
  // of leaving a ragged last row.
  const [pageSize, setPageSize] = useState(9);
  const { definitions, total, loading, error, refresh } = useDefinitions(tenant, {
    keyword, page, pageSize,
  });

  const [editing, setEditing] = useState<DefinitionDTO | 'new' | null>(null);
  const [form, setForm] = useState<DefinitionForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<DefinitionDTO | null>(null);

  // A definition's model must be one the engine can route to, so the choices
  // come from a Bot's catalogue rather than a bundled list. The catalogue is the
  // same for every Bot on a deployment, so any of the caller's Bots will answer
  // it — the library reads the first one it finds rather than asking the user to
  // pick a Bot it has nowhere to use.
  const resolved = getCapabilities().getHumanIdentity();
  const userId = resolved.status === 'available' ? resolved.value?.userId ?? null : null;
  const { chatBots, isLoading: botsLoading } = useOwnedBots(userId, Boolean(userId));
  const catalogBot = useMemo(
    () => chatBots.find((bot) => (bot.status ?? 'ACTIVE') === 'ACTIVE') ?? chatBots[0] ?? null,
    [chatBots],
  );
  const catalog = useBotModelCatalog(catalogBot, userId);

  const openCreate = () => {
    setForm(EMPTY_FORM);
    setFormError(null);
    setEditing('new');
  };

  const openEdit = (definition: DefinitionDTO) => {
    // A definition with no stored manifest still has a document: the platform
    // synthesizes one from 指令. Showing an empty editor made the card's
    // 「合成 SOUL.md」 badge disagree with the form, and looked like the persona
    // had been lost.
    const stored = definition.manifest_document ?? '';
    setForm({
      name: definition.name,
      role: definition.role,
      instructions: definition.instructions,
      model: definition.model ?? null,
      manifestDocument: stored.trim() ? stored : synthesizeManifest(definition.instructions),
      // Pristine = what the editor opened with, so an untouched synthesized
      // document is not submitted as if the user had written it.
      manifestPristine: stored.trim() ? '' : synthesizeManifest(definition.instructions),
    });
    setFormError(null);
    setEditing(definition);
  };

  // A run detail can link straight to the definition it was submitted from.
  // Opening it here rather than on a page of its own keeps one editor: a
  // definition is revised by whatever shows it, and two entry points would drift.
  //
  // The link carries the name as well as the id. The list is paged nine at a
  // time, so the definition being asked for is usually on another page; without
  // narrowing first the page would have to find it by scanning, and a definition
  // past page one could never be reached.
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedDefinition = searchParams.get('definition') ?? '';
  const requestedName = searchParams.get('name') ?? '';
  const filterApplied = useRef(false);
  useEffect(() => {
    if (!requestedDefinition || filterApplied.current) return;
    filterApplied.current = true;
    if (requestedName) setKeyword(requestedName);
    setPage(1);
    // The filter stays: the user arrived looking for this one, and an empty
    // search box over a list they did not choose would be confusing.
    const next = new URLSearchParams(searchParams);
    next.delete('definition');
    next.delete('name');
    setSearchParams(next, { replace: true });
  }, [requestedDefinition, requestedName, searchParams, setSearchParams]);

  // Land on the definition rather than opening its editor: the reader came from
  // a run to see what that submission was made of, and an editor is a place to
  // change it. The matching card is called out so it is not just one of nine.
  const highlighted = requestedDefinition;
  const highlightedRef = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (!highlighted || loading) return;
    // Optional: jsdom and older browsers do not implement it, and a missing
    // scroll must not take the page down.
    highlightedRef.current?.scrollIntoView?.({ block: 'center' });
  }, [highlighted, loading, definitions]);

  const close = () => {
    setEditing(null);
    setFormError(null);
  };


  const save = async () => {
    if (!editing) return;
    setBusy(true);
    setFormError(null);
    const outcome = await saveDefinition(tenant, form, editing);
    setBusy(false);
    if (!outcome.ok) {
      setFormError(outcome.error ?? '保存失败');
      return;
    }
    notifySuccess(editing === 'new' ? '定义已保存到个人库' : '定义已更新');
    close();
    refresh();
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    try {
      await deleteDefinition(tenant, pendingDelete.definition_id);
      notifySuccess('定义已删除');
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : '删除失败');
    } finally {
      setPendingDelete(null);
      refresh();
    }
  };

  return (
    <section className="flex flex-col gap-3" aria-label="我的 Agent 库">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="m-0 text-sm font-semibold">我的 Agent 库 · {total}</h3>
        <Button type="button" size="sm" variant="outline" onClick={openCreate}>
          <Plus className="mr-1 size-3.5" aria-hidden />
          新建 Agent 定义
        </Button>
      </div>

      <Input
        aria-label="搜索定义"
        className="max-w-sm"
        placeholder="按名称搜索定义"
        value={keyword}
        onChange={(event) => {
          setKeyword(event.target.value);
          // A new filter is a new result set; staying on page 4 of the old one
          // would show an empty page.
          setPage(1);
        }}
      />

      {error ? (
        <p role="alert" className="m-0 text-xs text-destructive">
          {error}
        </p>
      ) : null}

      {!loading && !definitions.length ? (
        <Empty
          title="还没有保存的 Agent 定义"
          description="新建 Agent 定义后，可以在配置任务时直接引用。"
        />
      ) : (
        <DefinitionCardList
          definitions={definitions}
          highlighted={highlighted}
          highlightedRef={highlightedRef}
          onEdit={openEdit}
          onDelete={setPendingDelete}
        />
      )}

      {!loading && total > 0 ? (
        <Pagination
          current={page}
          pageSize={pageSize}
          total={total}
          onChange={setPage}
          onPageSizeChange={(next) => {
            setPageSize(next);
            setPage(1);
          }}
          // Multiples of three: the grid is three columns, so any other size
          // leaves a ragged last row.
          pageSizeOptions={[9, 18, 36]}
          layout="between"
        />
      ) : null}


      <DefinitionEditorDialog
        open={editing !== null}
        isNew={editing === 'new'}
        form={form}
        onFormChange={setForm}
        formError={formError}
        busy={busy}
        onSave={() => void save()}
        onClose={close}
        catalog={catalog}
        botsLoading={botsLoading}
        catalogBot={catalogBot}
      />

      <ConfirmDialog
        title="删除定义"
        description={
          pendingDelete ? `删除「${pendingDelete.name}」？历史记录仍保留，但不能再被引用。` : undefined
        }
        open={pendingDelete !== null}
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => void confirmDelete()}
        confirmText="删除"
        confirmVariant="destructive"
      />
    </section>
  );
}