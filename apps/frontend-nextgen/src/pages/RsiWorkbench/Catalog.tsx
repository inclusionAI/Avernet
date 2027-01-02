import { Button } from '@/components/ui/Button';
import { Textarea } from '@/components/ui/Textarea';
import { BookCopy, ChevronRight, Layers3, Plus } from 'lucide-react';
import React, { useState } from 'react';
import { esc, useRead, useWrite, type Capabilities, type Page, type Preset } from './api';
import { Hint, Json, Status, when } from './common';
import type { Draft } from './Editor';

type Item = {
  name: string;
  enabled?: boolean;
  etag?: string;
  version?: string;
  strategy_id?: string;
  profile_id?: string;
  profile_ref?: string;
  version_id?: string;
  status?: string;
  active?: string;
  versions?: Record<string, { etag?: string; active?: string; releases?: string[] }>;
  created_at?: string;
  updated_at?: string;
};
interface Props {
  path: string;
  caps: Capabilities;
  refresh: number;
  edit: (d: Draft) => void;
  changed: () => void;
}
const profiles = 'bot/evaluation-profiles';
const names: Record<string, string> = {
  strategies: '策略',
  [profiles]: 'Bot 评测方案',
  'bot/benchmarks': '评测集',
  'bot/evaluators': '评测器',
  'evaluation-profiles': '内置方案',
};
const seeds: Record<string, unknown> = {
  strategies: { name: '', version: '1.0.0', type: 'prompt', template: 'bot-prompt-v1', prompt: '' },
  'bot/benchmarks': { name: '', version: '1', cases: [{ case_id: 'q1', turns: [''], reference: [''] }] },
  'bot/evaluators': { name: '', version: '1', rule: { kind: 'llm_judge', model: '', pass_score: 7, rubric: '' } },
  [profiles]: { evaluation: { profile_ref: 'bot-registered@1.0.0', benchmark_ref: '', evaluator_ref: '' } },
};
function Registration({ path, done, row }: { path: string; done: () => void; row?: Item }) {
  const strategy = path === 'strategies';
  const [body, set] = useState(
    JSON.stringify({ ...(seeds[path] as object), ...(row ? { name: row.name } : {}) }, null, 2),
  );
  const [file, upload] = useState<File>();
  const { send, error, setError, saving } = useWrite();
  function chooseTemplate(template: string) {
    try {
      const current = JSON.parse(body);
      if (current.type !== 'prompt') throw new Error('ZIP 策略包请使用登记文件中声明的协议。');
      set(JSON.stringify({ ...current, template }, null, 2));
      setError('');
    } catch (e) {
      setError(String(e));
    }
  }
  function submit() {
    try {
      const payload = JSON.parse(body);
      if (payload.type === 'bundle' && !file) throw new Error('请选择策略 ZIP 文件');
      const url = row && strategy ? 'strategies/' + esc(row.strategy_id!) + '/versions' : path;
      const tag = strategy ? row?.versions?.[payload.version]?.etag : row?.etag;
      void send(url, payload, done, tag, payload.type === 'bundle' ? file : undefined);
    } catch (e) {
      setError(String(e));
    }
  }
  return (
    <fieldset className="rs-inset rs-form" disabled={saving}>
      {strategy && (
        <>
          <p>选择提示词模板并填写名称、版本和提示词，或直接导入登记文件及 ZIP 策略包。新版本需保持策略名称一致。</p>
          <div className="rs-actions">
            <Button onClick={() => chooseTemplate('bot-prompt-v1')}>Bot 提示词模板</Button>
            <Button onClick={() => chooseTemplate('repo-prompt-v1')}>AICoding 提示词模板</Button>
          </div>
        </>
      )}
      <label>
        导入 JSON 文件
        <input
          type="file"
          accept=".json"
          onChange={async (e) => {
            const f = e.target.files?.[0];
            if (f) set(await f.text());
          }}
        />
      </label>
      <label>
        登记内容
        <Textarea className="rs-code" value={body} onChange={(e) => set(e.target.value)} />
      </label>
      {strategy && (
        <label>
          策略包（仅 bundle 类型需要）
          <input type="file" accept=".zip" onChange={(e) => upload(e.target.files?.[0])} />
        </label>
      )}
      {error && <Hint error={error} />}
      <div className="rs-actions">
        <Button className="rs-primary" onClick={submit}>
          确认登记
        </Button>
      </div>
    </fieldset>
  );
}
function Manage({ path, row, id, can, done }: { path: string; row: Item; id: string; can: boolean; done: () => void }) {
  const [add, setAdd] = useState(false);
  const [reason, write] = useState('');
  const [inspect, view] = useState('');
  const { send, error, saving } = useWrite();
  const url = path + '/' + esc(id);
  const strategy = path === 'strategies';
  const content = useRead<unknown>(inspect || (path === 'evaluation-profiles' ? '' : url));
  const transitions: Record<string, string[]> = {
    draft: ['active', 'disabled'],
    active: ['approved', 'disabled'],
    approved: ['disabled'],
    disabled: ['active'],
  };
  const submit = (op: string, body: unknown, etag?: string) => send(url + op, body, done, etag);
  return (
    <fieldset className="rs-inset rs-form" disabled={saving}>
      <div className="rs-actions">
        {strategy && <Button onClick={() => view(url + '/metrics')}>使用指标</Button>}
        {can && row.versions && <Button onClick={() => setAdd(!add)}>登记新版本</Button>}
      </div>
      {add && <Registration path={path} row={row} done={done} />}
      {can && (strategy || path === profiles) && (
        <div className="rs-save">
          <input
            placeholder="填写变更理由"
            aria-label="变更理由"
            value={reason}
            onChange={(e) => write(e.target.value)}
          />
          {strategy ? (
            <Button disabled={!reason.trim()} onClick={() => submit(row.enabled ? ':disable' : ':enable', { reason })}>
              {row.enabled ? '停用策略' : '启用策略'}
            </Button>
          ) : (
            (transitions[row.status || ''] || []).map((status) => (
              <Button
                key={status}
                disabled={!reason.trim()}
                onClick={() => submit(':transition', { reason, status }, row.etag)}
              >
                {{ active: '启用', disabled: '停用', approved: '批准' }[status]}
              </Button>
            ))
          )}
        </div>
      )}
      {strategy &&
        Object.entries(row.versions || {}).map(([v, h]) => (
          <div key={v} className="rs-actions">
            <Button onClick={() => view(url + '/versions/' + esc(v))}>查看 {v}</Button>
            {can &&
              h.releases
                ?.filter((r) => r !== h.active)
                .map((r) => (
                  <Button
                    key={r}
                    onClick={() => {
                      if (window.confirm('确认将 ' + v + ' 回滚到 ' + r + '？'))
                        void submit(':rollback', { version: v, release_id: r }, h.etag);
                    }}
                  >
                    回滚至 {r.slice(0, 12)}
                  </Button>
                ))}
          </div>
        ))}
      {Array.isArray(row.versions) &&
        row.versions.map((v: { version: string }) => (
          <div key={v.version} className="rs-actions">
            <Button onClick={() => view(url + '/versions/' + esc(v.version))}>查看 {v.version}</Button>
            {can && v.version !== row.active && (
              <Button onClick={() => submit(':activate', { version: v.version }, row.etag)}>启用此版本</Button>
            )}
          </div>
        ))}
      {error && <Hint error={error} />}
      {content.error ? <Hint error={content.error} /> : <Json value={content.data || row} />}
    </fieldset>
  );
}
function Records({ path, caps, refresh, changed }: Props) {
  const { data, error } = useRead<Page<Item>>(path, refresh, true);
  const [record, choose] = useState<Item>();
  const [creating, create] = useState(false);
  const can = caps.publisher && !!seeds[path];
  return (
    <section className="rs-card">
      <div className="rs-head">
        <h3>
          {names[path]} <small>{data?.total ?? ''}</small>
        </h3>
        {can && (
          <Button
            className="rs-primary"
            onClick={() => {
              create(!creating);
              choose(undefined);
            }}
          >
            <Plus />
            登记{names[path]}
          </Button>
        )}
      </div>
      {creating && (
        <Registration
          path={path}
          done={() => {
            create(false);
            changed();
          }}
        />
      )}
      {!data ? (
        <Hint error={error} loading />
      ) : data.items.length === 0 ? (
        <Hint>暂无{names[path]}</Hint>
      ) : (
        data.items.map((r) => {
          const id = r.strategy_id || r.profile_id || r.profile_ref || r.name;
          return (
            <React.Fragment key={id}>
              <Button
                className="rs-line"
                aria-expanded={record === r}
                onClick={() => {
                  choose(record === r ? undefined : r);
                  create(false);
                }}
              >
                <Layers3 />
                <span>
                  <b>{r.name || id}</b>
                  <small>
                    {r.name && id !== r.name
                      ? id
                      : r.active
                      ? '当前版本 ' + r.active
                      : r.updated_at
                      ? when(r.updated_at)
                      : ''}
                  </small>
                </span>
                {r.status && <Status value={r.status} />}
                {r.enabled !== undefined && <Status value={r.enabled ? 'active' : 'disabled'} />}
                <ChevronRight />
              </Button>
              {id === (record?.strategy_id || record?.profile_id || record?.profile_ref || record?.name) && (
                <Manage
                  path={path}
                  row={r}
                  id={id}
                  can={can}
                  done={() => {
                    choose(undefined);
                    changed();
                  }}
                />
              )}
            </React.Fragment>
          );
        })
      )}
    </section>
  );
}
export function Catalog(props: Props) {
  const [path, select] = useState(props.path);
  const evaluation = props.path === profiles;
  return (
    <>
      {evaluation && props.caps.operator && (
        <div className="rs-tabs">
          {[profiles, 'bot/benchmarks', 'bot/evaluators', 'evaluation-profiles'].map((k) => (
            <Button key={k} aria-pressed={path === k} onClick={() => select(k)}>
              {names[k]}
            </Button>
          ))}
        </div>
      )}
      <Records {...props} key={path} path={path} />
    </>
  );
}
export function Presets({ edit, refresh }: Pick<Props, 'edit' | 'refresh'>) {
  const { data, error } = useRead<Page<Preset>>('task-configs', refresh, true);
  const [selected, choose] = useState('');
  const versions = useRead<Page<Preset>>(selected ? 'task-configs/' + esc(selected) + '/versions' : '', refresh, true);
  return (
    <section className="rs-card">
      <h3>个人配置</h3>
      {!data ? (
        <Hint error={error} loading />
      ) : data.items.length === 0 ? (
        <Hint>预览进化任务后，即可将配置保存到这里。</Hint>
      ) : (
        data.items.map((p) => (
          <div key={p.preset_id}>
            <div className="rs-line">
              <BookCopy />
              <span>
                <b>{p.name}</b>
                <small>
                  {p.config.target.type === 'bot' ? 'Bot' : 'AICoding'} · v{p.version} · {when(p.created_at)}
                </small>
              </span>
              <Button onClick={() => choose(selected === p.preset_id ? '' : p.preset_id)}>历史版本</Button>
              <Button onClick={() => edit({ config: p.config, preset: p })}>使用配置</Button>
            </div>
            {selected === p.preset_id && (
              <div className="rs-inset">
                {versions.error && <Hint error={versions.error} />}
                {versions.data?.items.map((v) => (
                  <details key={v.etag}>
                    <summary>
                      v{v.version} · {v.name} · {when(v.created_at)}
                    </summary>
                    <Json value={v.config} />
                    <Button onClick={() => edit({ config: v.config, preset: p })}>基于此版本创建</Button>
                  </details>
                ))}
              </div>
            )}
          </div>
        ))
      )}
    </section>
  );
}
