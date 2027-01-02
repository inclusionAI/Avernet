import { Button } from '@/components/ui/Button';
import { ArrowLeft, Check, ChevronRight, Play, Save, SlidersHorizontal } from 'lucide-react';
import { useState } from 'react';
import { esc, useRead, useWrite, type Capabilities, type Config, type Page, type Preset } from './api';
import { Hint, Json, Mark } from './common';
import { versionLabel, type Dataset, type Version } from './Datasets';

interface Entry {
  config?: Config;
  preset?: Preset;
  template?: string;
  dataset?: { dataset_id: string; version_id: string };
}
interface Props extends Entry {
  caps: Capabilities;
  back: () => void;
  started: (id: string) => void;
  saved: () => void;
}
export type Draft = Entry;
type Strategy = { name: string; enabled: boolean; versions: Record<string, unknown> };
type Profile = { profile_id: string; status: string };
function taskKind(config: Config) {
  if (config.target?.type === 'bot') return 'Bot 进化';
  if (config.target?.type !== 'aicoding') throw new Error('请指定 Bot 或 AICoding 任务类型');
  return config.evaluation?.mode === 'candidate_only' && config.target.version === '1207'
    ? '12.07 策略实验'
    : 'AICoding 进化';
}

function Confirmation({ config }: { config: Config }) {
  const bot = config.target.type === 'bot';
  const dataset = config.inputs.dataset;
  const handoff = !config.evaluation.enabled
    ? '仅运行策略，不评测或交付'
    : bot
    ? config.delivery?.auto_apply_best_to_draft
      ? '达标后写入草稿，正式发布仍由你确认'
      : '不自动写入草稿'
    : config.evaluation.mode === 'candidate_only'
    ? '仅评候选，不创建 PR'
    : config.delivery?.create_pr_after_approval
    ? '审核通过后创建 PR，不自动合并'
    : '不自动创建 PR';
  return (
    <div className="rs-note">
      <b>{taskKind(config)} · {bot ? config.target.bot_id : config.target.version} · 最多 {config.budget.max_rounds} 轮</b>
      <p>策略　{config.strategy.ref}</p>
      {!bot && dataset && (
        <p>数据集　{typeof dataset === 'string' ? dataset : dataset.dataset_id + ' · ' + (dataset.version_id || '最新就绪版本')}</p>
      )}
      <p>{handoff}</p>
      <small>预检已通过。确认后才会创建任务，运行时会再次检查权限和执行环境。</small>
    </div>
  );
}

function Form({
  initial,
  caps,
  started,
  preset,
  saved,
  remember,
}: Props & { initial: Config; remember: (dataset: Config['inputs']['dataset']) => void }) {
  const [cfg, set] = useState(initial);
  const [name, setName] = useState(preset?.name || '');
  const [preview, show] = useState<Config>();
  const [json, edit] = useState<string>();
  const [scope, text] = useState(() =>
    Array.isArray(initial.target.scope)
      ? initial.target.scope.join('\n')
      : Object.entries(initial.target.scope)
          .flatMap(([repo, paths]) => paths.map((p) => repo + ':' + p))
          .join('\n'),
  );
  const { send, saving, error, setError } = useWrite();
  const bot = cfg.target.type === 'bot',
    score = cfg.evaluation.mode === 'candidate_only';
  const strategies = useRead<Page<Strategy>>(caps.operator ? 'strategies' : '', 0, true);
  const datasets = useRead<Page<Dataset>>(!bot ? 'datasets' : '', 0, true);
  const profiles = useRead<Page<Profile>>(bot ? 'bot/evaluation-profiles' : '', 0, true);
  const dataset = cfg.inputs.dataset;
  const options = datasets.data?.items || [];
  const byName = options.filter((d) => d.name === dataset);
  const did =
    typeof dataset === 'string' ? (byName.length === 1 ? byName[0].dataset_id : undefined) : dataset?.dataset_id;
  const versions = useRead<Page<Version>>(did ? 'datasets/' + esc(did) + '/versions' : '', 0, true);
  function update(p: Partial<Config>) {
    if (!bot && p.inputs && p.inputs.dataset !== dataset) remember(p.inputs.dataset);
    set({ ...cfg, ...p });
    show(undefined);
    setError('');
  }
  function build() {
    if (json !== undefined) {
      const parsed = JSON.parse(json);
      if (parsed?.config_version !== 1) throw new Error('请选择 V1 任务配置');
      const kind = taskKind(parsed);
      if (kind !== taskKind(initial)) throw new Error('配置与当前任务类型不符，请切换到「' + kind + '」后再导入');
      return parsed as Config;
    }
    const lines = scope
      .split('\n')
      .map((v) => v.trim())
      .filter(Boolean);
    const repos: Record<string, string[]> = Object.create(null);
    if (!bot)
      for (const line of lines) {
        const [repo, path, ...rest] = line.split(':');
        if (!repo || !path || rest.length) throw new Error('每行填写 仓库名:相对路径');
        (repos[repo] ||= []).push(path);
      }
    const result = { ...cfg, target: { ...cfg.target, scope: bot ? lines : repos } };
    if (!result.name?.trim()) delete result.name;
    return result;
  }
  function validate() {
    try {
      const c = build();
      void send<Config>('task-config:preview', c, show);
    } catch (e) {
      setError(String(e));
    }
  }
  const allowed = bot || score || !cfg.delivery?.create_pr_after_approval || caps.pr_delivery;
  const auto = bot ? 'auto_apply_best_to_draft' : 'create_pr_after_approval';
  if (preview)
    return (
      <section className="rs-card">
        <h3>
          <Check />
          配置已通过预检
        </h3>
        <Confirmation config={preview} />
        <Json value={preview} />
        <fieldset disabled={saving}>
          <div className="rs-actions">
            <Button
              onClick={() => {
                show(undefined);
                setError('');
              }}
            >
              返回修改
            </Button>
            <Button
              className="rs-primary"
              onClick={() => send<{ run_id: string }>('runs', preview, (r) => started(r.run_id))}
            >
              <Play />
              确认发起
            </Button>
          </div>
          <div className="rs-save">
            <input
              aria-label="配置名称"
              placeholder="输入配置名称，保存后可重复使用"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <Button disabled={!name.trim()} onClick={() => send('task-configs', { name, config: preview }, saved)}>
              <Save />
              另存为个人配置
            </Button>
            {preset && (
              <Button
                disabled={!name.trim()}
                onClick={() =>
                  send(
                    'task-configs/' + esc(preset.preset_id) + '/versions',
                    { name, config: preview },
                    saved,
                    preset.etag,
                  )
                }
              >
                保存新版本
              </Button>
            )}
          </div>
        </fieldset>
        {error && <Hint error={error} />}
      </section>
    );
  return (
    <fieldset className="rs-card rs-form" disabled={saving}>
      <div className="rs-head">
        <h3>
          <SlidersHorizontal />
          任务配置
        </h3>
        <Button
          onClick={() => {
            try {
              edit(json === undefined ? JSON.stringify(build(), null, 2) : undefined);
              setError('');
            } catch (e) {
              setError(String(e));
            }
          }}
        >
          {json === undefined ? '编辑完整 JSON' : '放弃 JSON 修改'}
        </Button>
      </div>
      {json !== undefined ? (
        <label>
          完整任务配置
          <textarea className="rs-code" value={json} onChange={(e) => edit(e.target.value)} />
        </label>
      ) : (
        <>
          <div className="rs-fields">
            <label>
              任务名称
              <input
                value={cfg.name || ''}
                placeholder="可选，例如提升多轮回答准确率"
                onChange={(e) => update({ name: e.target.value })}
              />
            </label>
            {bot ? (
              <label>
                服务 Bot 地址
                <input
                  placeholder="Bot ID 或完整地址"
                  value={cfg.target.bot_id || ''}
                  onChange={(e) => update({ target: { ...cfg.target, bot_id: e.target.value } })}
                />
              </label>
            ) : (
              <label>
                仓库起点
                <input
                  disabled={score}
                  value={cfg.target.version || ''}
                  onChange={(e) => update({ target: { ...cfg.target, version: e.target.value } })}
                />
              </label>
            )}
            <label>
              策略版本
              <input
                list="rs-strategies"
                disabled={!caps.operator}
                value={cfg.strategy.ref}
                onChange={(e) => update({ strategy: { ...cfg.strategy, ref: e.target.value } })}
              />
              <datalist id="rs-strategies">
                {strategies.data?.items
                  .filter((s) => s.enabled)
                  .flatMap((s) =>
                    Object.keys(s.versions).map((v) => <option key={s.name + v} value={s.name + '@' + v} />),
                  )}
              </datalist>
            </label>
            <label>
              评测方案
              <input
                list="rs-profiles"
                disabled={score}
                value={cfg.evaluation.profile_ref || ''}
                onChange={(e) => update({ evaluation: { ...cfg.evaluation, profile_ref: e.target.value } })}
              />
              <datalist id="rs-profiles">
                {profiles.data?.items
                  .filter((p) => p.status === 'approved')
                  .map((p) => (
                    <option key={p.profile_id} value={p.profile_id} />
                  ))}
              </datalist>
            </label>
          </div>
          {bot ? (
            <>
              <label>
                进化目标
                <textarea
                  rows={3}
                  value={cfg.strategy.goal || ''}
                  onChange={(e) => update({ strategy: { ...cfg.strategy, goal: e.target.value } })}
                />
              </label>
              <div className="rs-checks">
                {(['include_sessions', 'include_feedback', 'include_candidates'] as const).map((k, i) => (
                  <label key={k}>
                    <input
                      type="checkbox"
                      checked={!!cfg.inputs[k]}
                      onChange={(e) => update({ inputs: { ...cfg.inputs, [k]: e.target.checked } })}
                    />
                    {['历史会话', '用户反馈', '历史候选'][i]}
                  </label>
                ))}
              </div>
            </>
          ) : (
            <div className="rs-fields">
              <label>
                输入数据集
                <select
                  value={did || ''}
                  onChange={(e) =>
                    update({ inputs: { ...cfg.inputs, dataset: e.target.value ? { dataset_id: e.target.value } : '' } })
                  }
                >
                  <option value="">
                    {typeof dataset === 'string' && dataset && !did ? dataset + '（请确认数据集）' : '选择数据集'}
                  </option>
                  {did && !options.some((d) => d.dataset_id === did) && <option value={did}>{did}</option>}
                  {options.map((d) => (
                    <option key={d.dataset_id} value={d.dataset_id}>
                      {d.name} · {d.source.ref}
                      {options.some((x) => x.name === d.name && x.dataset_id !== d.dataset_id)
                        ? ' · ' + d.dataset_id
                        : ''}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                数据版本
                <select
                  disabled={!did}
                  value={typeof dataset === 'object' ? dataset.version_id || '' : ''}
                  onChange={(e) =>
                    update({
                      inputs: {
                        ...cfg.inputs,
                        dataset: { dataset_id: did!, ...(e.target.value ? { version_id: e.target.value } : {}) },
                      },
                    })
                  }
                >
                  <option value="">最新就绪版本</option>
                  {typeof dataset === 'object' &&
                    dataset.version_id &&
                    !versions.data?.items.some((v) => v.version_id === dataset.version_id && v.status === 'ready') && (
                      <option value={dataset.version_id}>{dataset.version_id}（待核验）</option>
                    )}
                  {versions.data?.items
                    .filter((v) => v.status === 'ready')
                    .map((v) => (
                      <option key={v.version_id} value={v.version_id}>
                        {versionLabel(v)}
                      </option>
                    ))}
                </select>
              </label>
              {(datasets.error || versions.error) && <Hint error={datasets.error || versions.error} />}
              {did && versions.data && !versions.data.items.some((v) => v.status === 'ready') && (
                <p className="rs-note">尚无就绪版本，请在「数据集」查看导入状态。</p>
              )}
              <label>
                历史评测 ID（可选）
                <input
                  value={cfg.inputs.evaluation_id || ''}
                  placeholder="使用已有评测反馈"
                  onChange={(e) => {
                    const inputs = { ...cfg.inputs };
                    if (e.target.value.trim()) inputs.evaluation_id = e.target.value.trim();
                    else delete inputs.evaluation_id;
                    update({ inputs });
                  }}
                />
              </label>
            </div>
          )}
          <label>
            可修改范围
            <textarea rows={score ? 7 : 3} value={scope} onChange={(e) => text(e.target.value)} />
            <small>每行一条{bot ? '路径' : '仓库名:路径'}。* 匹配单层，** 可跨目录。只选择允许修改的文件。</small>
          </label>
          <div className="rs-fields">
            <label>
              最多轮数
              <input
                type="number"
                min={1}
                max={10}
                value={cfg.budget.max_rounds}
                onChange={(e) => update({ budget: { ...cfg.budget, max_rounds: Number(e.target.value) } })}
              />
            </label>
            <label>
              连续无变化后停止（轮）
              <input
                type="number"
                min={1}
                max={10}
                value={cfg.early_stop?.consecutive_no_change ?? 2}
                onChange={(e) =>
                  update({ early_stop: { ...cfg.early_stop, consecutive_no_change: Number(e.target.value) } })
                }
              />
            </label>
            {!score && (
              <>
                <label>
                  至少多通过（题）
                  <input
                    type="number"
                    min={1}
                    value={cfg.delivery?.min_passed_gain ?? 1}
                    onChange={(e) => update({ delivery: { ...cfg.delivery, min_passed_gain: Number(e.target.value) } })}
                  />
                </label>
                {bot ? (
                  <label>
                    或均分至少提升
                    <input
                      type="number"
                      step="0.1"
                      value={cfg.delivery?.min_judge_gain ?? 0.5}
                      onChange={(e) =>
                        update({ delivery: { ...cfg.delivery, min_judge_gain: Number(e.target.value) } })
                      }
                    />
                  </label>
                ) : (
                  <label>
                    最多回退（题）
                    <input
                      type="number"
                      min={0}
                      value={cfg.delivery?.max_regressions ?? 0}
                      onChange={(e) =>
                        update({ delivery: { ...cfg.delivery, max_regressions: Number(e.target.value) } })
                      }
                    />
                  </label>
                )}
              </>
            )}
          </div>
          <div className="rs-checks">
            <label>
              <input
                type="checkbox"
                checked={cfg.early_stop?.stop_on_all_passed ?? true}
                onChange={(e) => update({ early_stop: { ...cfg.early_stop, stop_on_all_passed: e.target.checked } })}
              />
              全部通过后停止
            </label>
            {!score && (
              <label>
                <input
                  type="checkbox"
                  checked={!!cfg.delivery?.[auto]}
                  onChange={(e) => update({ delivery: { ...cfg.delivery, [auto]: e.target.checked } })}
                />
                {bot ? '达标后交付草稿，正式发布由你确认' : '在 RSI 审核后创建 PR，保留人工合并'}
              </label>
            )}
          </div>
          {score && <p className="rs-note">历史实验只评测候选，不创建 PR。请固定数据集版本后比较不同策略。</p>}
          {!allowed && <p className="rs-note">当前环境未启用 PR 交付。可以取消自动创建 PR 后发起实验。</p>}
        </>
      )}
      {error && <Hint error={error} />}
      <div className="rs-actions">
        <Button className="rs-primary" disabled={json === undefined && !allowed} onClick={validate}>
          预览配置
          <ChevronRight />
        </Button>
      </div>
    </fieldset>
  );
}

export function Editor(props: Props) {
  const historical = props.config?.target.version === '1207' && props.config.evaluation.mode === 'candidate_only';
  const [kind, select] = useState(
    props.template || (historical ? 'aicoding-1207' : props.config?.target.type) || 'bot',
  );
  const [useInitial, setInitial] = useState(!!props.config);
  const initial = useInitial ? props.config : undefined;
  // Preserve only the selected data, never the other template's evaluation or delivery policy.
  const [selection, remember] = useState<Config['inputs']['dataset']>(props.dataset ?? props.config?.inputs.dataset);
  const { data, error } = useRead<Config>(initial ? '' : 'task-templates/' + esc(kind));
  const config =
    initial ||
    (selection !== undefined && data?.target.type === 'aicoding'
      ? { ...data, inputs: { ...data.inputs, dataset: selection } }
      : data);
  const tabs = [
    ['bot', 'Bot 进化'],
    ...(props.caps.operator ? [['aicoding', 'AICoding 进化']] : []),
    ...(props.caps.experiments || []).map((k) => [k, k === 'aicoding-1207' ? '12.07 策略实验' : k]),
  ];
  return (
    <>
      <div className="rs-header">
        <Button onClick={props.back}>
          <ArrowLeft />
          返回
        </Button>
        <h2>发起进化</h2>
      </div>
      {!props.preset && (
        <div className="rs-choices">
          {tabs.map(([id, label]) => (
            <Button
              key={id}
              aria-pressed={kind === id}
              onClick={() => {
                if (id !== kind) {
                  select(id);
                  setInitial(false);
                }
              }}
            >
              <Mark bot={id === 'bot'} />
              {label}
            </Button>
          ))}
        </div>
      )}
      {config ? <Form key={kind} {...props} initial={config} remember={remember} /> : <Hint error={error} loading />}
    </>
  );
}
