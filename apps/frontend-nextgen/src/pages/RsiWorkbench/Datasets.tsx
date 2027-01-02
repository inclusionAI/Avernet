import { Button } from '@/components/ui/Button';
import { ChevronDown, Database, GitBranch, Play, Plus, RefreshCw } from 'lucide-react';
import { useEffect, useState } from 'react';
import { esc, useRead, useWrite, type Capabilities, type Page } from './api';
import { Choice, ChoiceItem } from './Choice';
import { Hint, Status, when } from './common';
import type { Draft } from './Editor';

type Source = { repository: string; ref: string; path: string };
export type Dataset = { dataset_id: string; name: string; source: Source };
export type Version = {
  version_id: string;
  status: string;
  archive_sha?: string;
  file_count?: number;
  task_count?: number;
  created_at: string;
};
type Catalog = Page<Dataset> & { sources?: Source[] };
type Props = { caps: Capabilities; refresh: number; changed: () => void; edit: (draft: Draft) => void };
export const versionLabel = (v: Version) =>
  [when(v.created_at), v.archive_sha?.slice(0, 10), v.version_id.slice(0, 11)].filter(Boolean).join(' · ');

function Register({
  sources,
  items,
  done,
  cancel,
}: {
  sources: Source[];
  items: Dataset[];
  done: (id: string) => void;
  cancel: () => void;
}) {
  const [name, setName] = useState('');
  const sourceKey = (item: Source) => JSON.stringify([item.repository, item.ref, item.path]);
  const [selected, choose] = useState(() => (sources.length ? sourceKey(sources[0]) : ''));
  const rule = sources.find((item) => sourceKey(item) === selected);
  const [ref, setRef] = useState('');
  const [path, setPath] = useState('tasks');
  const { send, error, saving } = useWrite();
  const source = {
    kind: 'git',
    repository: rule?.repository,
    ref: rule?.ref === '*' ? ref.trim() : rule?.ref,
    path: rule?.path === '*' ? path.trim().replace(/\/$/, '') : rule?.path,
  };
  const duplicate = items.some((item) => item.name === name.trim());
  const valid = !!rule && !!name.trim() && !duplicate && source.ref && source.path;
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (valid)
          void send<{ dataset_id: string }>('datasets', { name: name.trim(), source }, (d) => done(d.dataset_id));
      }}
    >
      <fieldset className="rs-inset rs-form" disabled={saving}>
        <h3>从 Git 分支导入</h3>
        <div className="rs-fields">
          <label>
            数据集名称
            <input
              required
              maxLength={160}
              value={name}
              placeholder="例如：客服历史任务"
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            数据仓库
            <Choice
              label="数据仓库"
              value={rule ? selected : ''}
              disabled={saving}
              onChange={(next) => {
                choose(next);
                setRef('');
                setPath('tasks');
              }}
            >
              {!rule && <ChoiceItem value="">重新选择数据仓库</ChoiceItem>}
              {sources.map((r) => (
                <ChoiceItem key={sourceKey(r)} value={sourceKey(r)}>
                  {r.repository}
                  {r.ref === '*' ? '' : ' · ' + r.ref}
                  {r.path === '*' ? '' : ' · ' + r.path}
                </ChoiceItem>
              ))}
            </Choice>
          </label>
          <label>
            数据分支
            <input
              required
              maxLength={240}
              disabled={rule?.ref !== '*'}
              placeholder="例如：experiments/v2"
              value={rule?.ref === '*' ? ref : rule?.ref || ''}
              onChange={(e) => setRef(e.target.value)}
            />
          </label>
          <label>
            数据目录
            <input
              required
              maxLength={241}
              disabled={rule?.path !== '*'}
              value={rule?.path === '*' ? path : rule?.path || ''}
              onChange={(e) => setPath(e.target.value)}
            />
          </label>
        </div>
        <p>
          填写仓库内的相对目录。导入会将该目录归档到共享存储，请仅选择可共享的数据。分支有新提交时，可在原数据集中导入新版本。
        </p>
        {!rule && <Hint error="原数据源已不可用，请重新选择数据仓库。" />}
        {duplicate && <Hint error="已有同名数据集。请更换名称，或在已有数据集中导入新版本。" />}
        {error && <Hint error={error} />}
        <div className="rs-actions">
          <Button className="rs-primary" type="submit" disabled={!valid}>
            确认导入
          </Button>
          <Button type="button" onClick={cancel}>
            取消
          </Button>
        </div>
      </fieldset>
    </form>
  );
}

function Versions({ item, edit, refresh, caps }: { item: Dataset } & Pick<Props, 'edit' | 'refresh' | 'caps'>) {
  const [tick, bump] = useState(0);
  const [submitted, track] = useState('');
  const url = 'datasets/' + esc(item.dataset_id) + '/versions';
  const { data, error } = useRead<Page<Version>>(url, refresh + tick, true);
  const action = useWrite();
  const waiting =
    data?.items.some((v) => v.status === 'pending') ||
    (!!submitted && !data?.items.some((v) => v.version_id === submitted));
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) bump((n) => n + 1);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [waiting, data]);
  return (
    <div className="rs-inset rs-form">
      <div className="rs-head">
        <h3>
          数据版本 <small>{data?.total}</small>
        </h3>
        <div className="rs-actions">
          <Button onClick={() => bump((n) => n + 1)}>
            <RefreshCw />
            刷新状态
          </Button>
          <Button
            disabled={!data || action.saving || waiting}
            onClick={() =>
              action.send<Version>(url, {}, (v) => {
                track(v.version_id);
                bump((n) => n + 1);
              })
            }
          >
            <Plus />
            导入新版本
          </Button>
        </div>
      </div>
      {waiting && <p className="rs-note">正在导入，每 10 秒更新一次。已就绪的历史版本仍可使用。</p>}
      {action.error && <Hint error={action.error} />}
      {!data ? (
        <Hint error={error} loading />
      ) : !data.items.length ? (
        <Hint>暂无版本，请导入新版本。</Hint>
      ) : (
        <div className="rs-scroll">
          <table>
            <thead>
              <tr>
                <th>导入时间 / 版本 ID</th>
                <th>状态</th>
                <th>Git 提交</th>
                <th>数据量</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((v) => {
                const dataset = { dataset_id: item.dataset_id, version_id: v.version_id };
                return (
                  <tr key={v.version_id}>
                    <td>
                      {when(v.created_at)}
                      <small>{v.version_id}</small>
                    </td>
                    <td>
                      <Status value={v.status} />
                    </td>
                    <td>
                      {v.archive_sha ? (
                        <details>
                          <summary>{v.archive_sha.slice(0, 10)}</summary>
                          <code>{v.archive_sha}</code>
                        </details>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td>
                      {typeof v.file_count === 'number'
                        ? v.file_count + ' 个文件'
                        : typeof v.task_count === 'number'
                        ? v.task_count + ' 条任务'
                        : '—'}
                    </td>
                    <td>
                      {v.status === 'ready' ? (
                        <div className="rs-actions">
                          <Button onClick={() => edit({ template: 'aicoding', dataset })}>
                            <Play />
                            发起进化
                          </Button>
                          {caps.experiments?.includes('aicoding-1207') && (
                            <Button onClick={() => edit({ template: 'aicoding-1207', dataset })}>12.07 实验</Button>
                          )}
                        </div>
                      ) : v.status === 'pending' ? (
                        '等待导入'
                      ) : (
                        '检查来源后重新导入'
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {data?.next_cursor && <p>仅展示最近 {data.items.length} 个版本。</p>}
    </div>
  );
}

export function Datasets({ caps, refresh, changed, edit }: Props) {
  const { data, error } = useRead<Catalog>('datasets', refresh, true, true);
  const [creating, create] = useState(false);
  const [expanded, expand] = useState('');
  const sources = data?.sources || [];
  return (
    <section className="rs-card">
      <div className="rs-head">
        <h3>
          数据集 <small>{data?.total}</small>
        </h3>
        {!creating && (
          <Button
            className="rs-primary"
            disabled={!sources.length}
            onClick={() => {
              create(true);
              expand('');
            }}
          >
            <Plus />
            登记数据集
          </Button>
        )}
      </div>
      {data && error && <Hint error={error} />}
      {data && !sources.length && <p className="rs-note">当前环境没有可登记的数据仓库，请检查数据源配置。</p>}
      {creating && (
        <Register
          sources={error ? [] : sources}
          items={data?.items || []}
          cancel={() => create(false)}
          done={(id) => {
            create(false);
            expand(id);
            changed();
          }}
        />
      )}
      {!data ? (
        <Hint error={error} loading />
      ) : !data.items.length && !creating ? (
        <Hint>暂无数据集</Hint>
      ) : (
        data.items.map((item) => {
          const open = expanded === item.dataset_id;
          return (
            <div key={item.dataset_id} className="rs-dataset">
              <Button
                className="rs-line"
                aria-expanded={open}
                onClick={() => {
                  expand(open ? '' : item.dataset_id);
                  create(false);
                }}
              >
                <span className="rs-mark">
                  <Database />
                </span>
                <span>
                  <b>{item.name}</b>
                  <small>
                    {item.source.repository} · {item.source.path}
                  </small>
                </span>
                <span className="rs-branch">
                  <GitBranch />
                  {item.source.ref}
                </span>
                <ChevronDown />
              </Button>
              {open && <Versions item={item} edit={edit} refresh={refresh} caps={caps} />}
            </div>
          );
        })
      )}
    </section>
  );
}
