import { GenomeBaselinePanel } from '@/components/rsi/GenomeBaselinePanel';
import { RsiParamsForm } from '@/components/rsi/RsiParamsForm';
import { RsiRunList } from '@/components/rsi/RsiRunNavigation';
import { RsiRunDetails } from '@/components/rsi/RsiRunDetails';
import { Button } from '@/components/ui/Button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Textarea } from '@/components/ui/Textarea';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { isRsiBindingCheckRejected, rsiDomainCode, rsiErrorMessage } from '@/services/rsi/errors';
import {
  getRsiBindings,
  getRsiCandidates,
  getRsiEvidence,
  initializeGenomeBaseline,
  listRsiRuns,
  listRsiStrategies,
  listRsiEvaluators,
  putRsiBindings,
  submitRsiRun,
  type BindingDocument,
  type RsiCandidate,
  type RsiEvidence,
  type RsiRun,
  type RsiStrategy,
} from '@/services/rsi/service';
import { rsiScopeKey, useRsiPanelStore, type RsiScope } from '@/stores/rsiPanelStore';
import { X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';

const field = 'w-full rounded-md border border-input bg-background p-2 text-sm';
// Radix reserves the empty string, and whitespace alone is not a valid binding ID or catalog reference.
const EMPTY_SELECTION = ' ';
const nativeStrategies = new Set(['clawevolve/bot-evolution@2.1.1', 'clawevolve/bot-evolution@2.1.2']);
const pretty = (value: unknown) => JSON.stringify(value, null, 2);

function RsiPanelBody({ scope }: { scope: RsiScope }) {
  const wide = useMediaQuery('(min-width: 1280px)');
  const close = useRsiPanelStore((state) => state.close);
  const [document, setDocument] = useState<BindingDocument | null>(null);
  const [draft, setDraft] = useState('[]');
  const [strategies, setStrategies] = useState<RsiStrategy[]>([]);
  const [evaluationRefs, setEvaluationRefs] = useState<string[]>([]);
  const [chosenStrategy, setChosenStrategy] = useState('');
  const [chosenEvaluator, setChosenEvaluator] = useState('');
  const [meetingBudget, setMeetingBudget] = useState('');
  const [goal, setGoal] = useState('');
  const native = nativeStrategies.has(chosenStrategy);
  const meeting = !native && chosenEvaluator.startsWith('examples/meeting-ifeval@');
  const validMeeting = chosenStrategy.startsWith('examples/meeting-llm@') && Number.isFinite(Number(meetingBudget)) && Number(meetingBudget) > 0;
  const [bindingId, setBindingId] = useState('');
  const [runParams, setRunParams] = useState<Record<string, unknown>>({});
  const [runs, setRuns] = useState<RsiRun[]>([]);
  const [total, setTotal] = useState(0);
  const [runId, setRunId] = useState('');
  const [evidence, setEvidence] = useState<RsiEvidence | null>(null);
  const [candidates, setCandidates] = useState<RsiCandidate[] | null>(null);
  const [error, setError] = useState('');
  const [baselineNote, setBaselineNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const pending = useRsiPanelStore((state) => state.attempts[rsiScopeKey(scope)]);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const dirty = document !== null && draft !== pretty(document.bindings);

  const loadConfiguration = useCallback(async () => {
    setLoaded(false);
    const [config, catalog] = await Promise.all([getRsiBindings(scope), listRsiStrategies(scope)]);
    const evaluators = (await listRsiEvaluators(scope)).evaluators;
    if (!alive.current) return;
    setEvaluationRefs(evaluators.map((item) => `${item.id}@${item.version}`));
    setChosenEvaluator('');
    setMeetingBudget('');
    setChosenStrategy('');
    setDocument(config);
    setDraft(pretty(config.bindings));
    setStrategies(catalog.strategies);
    setBindingId((id) => (config.bindings.some((item) => item.id === id) ? id : config.bindings[0]?.id ?? ''));
    setLoaded(true);
  }, [scope]);
  useEffect(() => {
    void loadConfiguration().catch((cause: unknown) => {
      if (alive.current) setError(rsiErrorMessage(cause, '配置读取失败，请检查 Bot 权限和 Backend RSI 配置。'));
    });
  }, [loadConfiguration]);

  useEffect(() => {
    if (!loaded) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    setEvidence(null);
    setCandidates(null);
    const poll = async () => {
      try {
        const list = await listRsiRuns(scope);
        const detail = runId ? await Promise.all([getRsiEvidence(scope, runId), getRsiCandidates(scope, runId)]) : null;
        if (!active) return;
        setRuns(list.runs);
        setTotal(list.total);
        if (detail) {
          setEvidence(detail[0]);
          setCandidates(detail[1].candidates);
        }
      } catch (cause) {
        if (active) setError(rsiErrorMessage(cause, '运行记录读取失败。界面状态不是服务端状态，请刷新核对。'));
      } finally {
        if (active) timer = setTimeout(() => void poll(), 3000);
      }
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [scope, runId, loaded]);

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (cause) {
      if (alive.current)
        setError(
          rsiErrorMessage(
            cause,
            '操作未确认：请检查权限、配置和服务日志。保存冲突需重新读取；提交重试会复用同一幂等键。',
          ),
        );
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  /** 冷启动兜底：缺基线时先走基因组侧的显式建基线（不 apply），再原样重试一次。 */
  async function withBaselineRetry(action: () => Promise<void>) {
    try {
      await action();
    } catch (cause) {
      if (rsiDomainCode(cause) !== 'no_genome_baseline') throw cause;
      setBaselineNote('这个 Bot 还没有基因组基线，正在以当前配置建立初始基线（不改动运行内容）…');
      try {
        await initializeGenomeBaseline(scope);
        await action();
      } catch (retryCause) {
        if (alive.current) setBaselineNote('');
        throw retryCause;
      }
      if (alive.current) setBaselineNote('初始基线已建立（只记录了当前配置，Bot 运行内容未改动）。');
    }
  }
  async function save() {
    if (!document) return;
    const parsed: unknown = JSON.parse(draft);
    if (!Array.isArray(parsed)) throw new Error('bindings must be an array');
    await withBaselineRetry(async () => {
      const saved = await putRsiBindings(scope, { bindings: parsed, etag: document.etag });
      if (!alive.current) return;
      setDocument(saved);
      setDraft(pretty(saved.bindings));
      const added = saved.bindings.filter((row) => !document.bindings.some((old) => old.id === row.id));
      setBindingId(added.length === 1 ? added[0].id : saved.bindings.find((row) => row.id === bindingId)?.id ?? saved.bindings[0]?.id ?? '');
    });
  }
  async function submit() {
    const attempt = useRsiPanelStore.getState().beginAttempt(scope, bindingId);
    // 幂等键在重试间保持不变：建基线前后是同一次提交。
    await withBaselineRetry(async () => {
      try {
        const result =
          Object.keys(runParams).length > 0
            ? await submitRsiRun(scope, attempt.bindingId, attempt.key, runParams)
            : await submitRsiRun(scope, attempt.bindingId, attempt.key);
        useRsiPanelStore.getState().confirmAttempt(scope, attempt.key);
        if (!alive.current) return;
        setRunId(result.run);
      } catch (cause) {
        // 仅明确的提交前绑定拒绝可解锁；未知结果仍须使用原键确认。
        if (isRsiBindingCheckRejected(cause)) {
          useRsiPanelStore.getState().confirmAttempt(scope, attempt.key);
        }
        throw cause;
      }
    });
  }
  const selected = runs.find((item) => item.id === runId);
  const activeBinding = document?.bindings.find((item) => item.id === bindingId);
  const activeStrategy = strategies.find(
    (item) => `${item.id}@${item.version}` === activeBinding?.strategy,
  );
  return (
    <aside
      aria-label="RSI任务副屏"
      role="region"
      style={{ width: wide ? 480 : undefined }}
      className="absolute inset-0 z-30 flex min-h-0 min-w-0 flex-col border-l bg-card text-card-foreground xl:static xl:shrink-0"
    >
      <header className="flex items-center justify-between border-b p-4">
        <h2 className="font-semibold">RSI任务</h2>
        <Button variant="ghost" size="icon" aria-label="关闭RSI任务" onClick={close}>
          <X className="size-4" />
        </Button>
      </header>
      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        <p className="break-all text-xs text-muted-foreground">
          Bot：{scope.botId} / 归属：{scope.ownerId}
          <br />
          Bot 级任务，不按聊天会话隔离。completed 仅表示策略结束，不代表评测通过或发布。
        </p>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {baselineNote ? <p className="text-xs text-muted-foreground">{baselineNote}</p> : null}
        <GenomeBaselinePanel scope={scope} />
        <section className="space-y-2" aria-label="RSI配置">
          <h3 className="font-medium">策略与绑定</h3>
          <p className="text-xs text-muted-foreground">
            已注册：{strategies.map((item) => `${item.id}@${item.version}（${item.conformance}）`).join('、') || '无'}
          </p>
          {loaded && <>
            <label htmlFor="rsi-strategy-release">策略版本</label>
            <Select value={chosenStrategy || EMPTY_SELECTION} onValueChange={(value) => setChosenStrategy(value === EMPTY_SELECTION ? '' : value)}>
              <SelectTrigger id="rsi-strategy-release"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value={EMPTY_SELECTION}>选择已登记策略</SelectItem>
                {strategies.map(({ id, version }) => (
                  <SelectItem key={`${id}@${version}`} value={`${id}@${version}`}>{id}@{version}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            {native ? <>
              <p className="text-sm">评测版本：ClawEvolve 原生 Bench（固定）</p>
              <label htmlFor="rsi-goal">进化目标</label>
              <Textarea id="rsi-goal" value={goal} onChange={(event) => setGoal(event.target.value)} />
              <p className="text-xs text-muted-foreground">仅用于专用测试 Bot。执行一轮，直接修改目标 Bot，通过后保留改动，无需 RSI 审批。原生任务不使用 RSI 费用上限。</p>
            </> : <>
            <label htmlFor="rsi-eval-release">评测版本</label>
            <Select value={chosenEvaluator || EMPTY_SELECTION} onValueChange={(value) => setChosenEvaluator(value === EMPTY_SELECTION ? '' : value)}>
              <SelectTrigger id="rsi-eval-release"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value={EMPTY_SELECTION}>选择已登记评测</SelectItem>
                {evaluationRefs.map((ref) => <SelectItem key={ref} value={ref}>{ref}</SelectItem>)}
              </SelectContent>
            </Select>
            {meeting && <>
              <label htmlFor="rsi-meeting-budget">本次会议策略预算上限（USD）</label>
              <input id="rsi-meeting-budget" className={field} type="number" step="any" min="0" value={meetingBudget} onChange={(e) => setMeetingBudget(e.target.value)} />
              <p className="text-xs text-muted-foreground">请选择 meeting-llm 策略；父版和候选各评 8 题，加上策略最多调用模型 17 次。预算须覆盖 17 次部署侧单次费用上限。</p>
            </>}
            <p className="text-xs text-muted-foreground">登记不代表可执行。仅允许已批准的镜像组合；会议 Skill 的 IFEval 是指令遵循检查，不会应用候选。</p>
            </>}
          </>}
          <label className="block text-sm" htmlFor="rsi-bindings">
            绑定配置（完整 JSON 数组）
          </label>
          <Textarea
            id="rsi-bindings"
            className="min-h-48 font-mono"
            value={draft}
            disabled={!loaded || busy || Boolean(pending)}
            onChange={(event) => setDraft(event.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={busy || Boolean(pending)} onClick={() => void act(loadConfiguration)}>
              重新读取配置
            </Button>
            <Button disabled={!loaded || busy || !dirty || Boolean(pending)} onClick={() => void act(save)}>
              保存配置
            </Button>
            <Button
              variant="outline"
              disabled={!loaded || busy || dirty || Boolean(pending) || !chosenStrategy || (native ? !goal.trim() : !chosenEvaluator || (meeting && !validMeeting))}
              onClick={() => {
                if (!document) return;
                setDraft(pretty([...document.bindings, native ? {
                  id: `manual-${Date.now()}`, strategy: chosenStrategy, evaluator: 'clawevolve/native-bench@1.0.0',
                  allowed_genes: ['persona/SOUL.md'], verification_profile: 'clawevolve-delegate@1',
                  params: { goal: goal.trim(), max_rounds: 1 },
                  budget: { max_wall_clock_s: 10800, max_usd: 0 },
                } : {
                  id: `manual-${Date.now()}`, strategy: chosenStrategy, evaluator: chosenEvaluator,
                  allowed_genes: [meeting ? 'skills/meeting-actions-local/SKILL.md' : 'persona/SOUL.md'],
                  verification_profile: meeting ? 'eval-only/meeting-ifeval-mini@1' : 'persona-heading-smoke@1',
                  budget: meeting ? { max_wall_clock_s: 1800, max_rollouts: 16, max_usd: Number(meetingBudget) }
                    : { max_wall_clock_s: 600, max_usd: 0 },
                }]));
              }}
            >
              {native ? '新增 ClawEvolve 手动绑定' : '新增手动绑定示例'}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            保存时会校验配置版本；如有冲突，请重新读取后再修改。只有同时满足策略能力、Bot 权限和预发放行范围的绑定才能执行。
          </p>
          <label className="block text-sm" htmlFor="rsi-binding">
            运行绑定
          </label>
          <Select
            value={bindingId || EMPTY_SELECTION}
            disabled={busy || Boolean(pending)}
            onValueChange={(value) => setBindingId(value === EMPTY_SELECTION ? '' : value)}
          >
            <SelectTrigger id="rsi-binding"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value={EMPTY_SELECTION}>请选择已保存的绑定</SelectItem>
              {document?.bindings.map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.id} · {item.strategy}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <RsiParamsForm
            schema={activeStrategy?.params_schema}
            value={runParams}
            onChange={setRunParams}
            disabled={busy || Boolean(pending)}
          />
          {document?.bindings.some((item) => item.id === bindingId && nativeStrategies.has(item.strategy)) && (
            <p className="text-sm">此绑定会直接修改目标测试 Bot，原生评测通过后立即保留。</p>
          )}
          <Button disabled={!loaded || busy || (!pending && (!bindingId || dirty))} onClick={() => void act(submit)}>
            {pending ? '重试同一次提交' : '启动RSI任务'}
          </Button>
          {pending ? (
            <p className="break-all text-xs text-muted-foreground">
              提交待确认，幂等键：{pending.key}
              。关闭/刷新面板仍会在当前浏览器标签页保留此键；请重试确认，不要新开标签重复提交。
            </p>
          ) : null}
        </section>
        <section className="space-y-2" aria-label="RSI运行记录">
          <h3 className="font-medium">
            最近运行（{runs.length}/{total}）
          </h3>
          <RsiRunList runs={runs} selectedId={runId} onSelect={setRunId} />
          {selected ? <RsiRunDetails scope={scope} selected={selected} evidence={evidence}
            candidates={candidates} act={act} busy={busy} /> : null}
        </section>
      </div>
    </aside>
  );
}

export function RsiPanel({ scope, enabled }: { scope?: RsiScope; enabled: boolean }) {
  const opened = useRsiPanelStore((state) => state.scope);
  if (!enabled || !scope || !opened || rsiScopeKey(scope) !== rsiScopeKey(opened)) return null;
  // Key prevents late reads and drafts from a different Bot leaking into this one.
  return <RsiPanelBody key={rsiScopeKey(scope)} scope={opened} />;
}
