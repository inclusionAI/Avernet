import { Button } from '@/components/ui/Button';
import { isRsiEnabled } from '@/services/rsi/enabled';
import {
  Activity,
  ArrowRight,
  CheckCheck,
  CircleDashed,
  GitCompare,
  History,
  Layers,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import { useRead, type Page, type Task } from './api';
import { Catalog, Presets } from './Catalog';
import { Choice, ChoiceItem } from './Choice';
import { Hint, Mark, Status, live, pending, points, state, title, when } from './common';
import { Datasets } from './Datasets';
import { Compare, Detail } from './Detail';
import { Editor, type Draft } from './Editor';
import './workbench.css';

const menus: Record<string, string> = {
  home: '进化概览',
  tasks: '进化任务',
  experiments: '实验对比',
  configs: '个人配置',
  strategies: '策略管理',
  datasets: '数据集',
  'bot/evaluation-profiles': '评测管理',
  reviews: '审批与交付',
};
type Screen = { tab: string; detail?: string; draft?: Draft };
function Overview({
  rows,
  go,
  open,
}: {
  rows: Task[];
  go: (tab: string, bucket?: string) => void;
  open: (id: string) => void;
}) {
  const review = rows.filter(pending);
  const stats = [
    { name: '进化任务', n: rows.length, icon: Layers, tab: 'tasks' },
    { name: '运行中', n: rows.filter((t) => live(t.status)).length, icon: Activity, tab: 'tasks', bucket: 'live' },
    { name: '待审核', n: review.length, icon: CircleDashed, tab: 'reviews', bucket: 'pending' },
    {
      name: '已交付',
      n: rows.filter((t) => ['draft', 'pr_created'].includes(state(t))).length,
      icon: CheckCheck,
      bucket: 'delivered',
      tab: 'reviews',
    },
  ];
  const days = Array.from({ length: 7 }, (_, i) => {
    const date = new Date();
    date.setDate(date.getDate() + i - 6);
    const day = rows.filter((t) => new Date(t.started_at).toDateString() === date.toDateString());
    return {
      key: date.getMonth() + 1 + '/' + date.getDate(),
      bot: day.filter((t) => t.kind === 'bot').length,
      total: day.length,
    };
  });
  const max = Math.max(1, ...days.map((d) => d.total));
  return (
    <>
      <div className="rs-stats">
        {stats.map((s) => (
          <Button className="rs-card" key={s.name} onClick={() => go(s.tab, s.bucket)}>
            <s.icon />
            <span>{s.name}</span>
            <strong>{s.n}</strong>
          </Button>
        ))}
      </div>
      <div className="rs-split">
        <section className="rs-card">
          <div className="rs-head">
            <h3>近七天发起趋势</h3>
            <small>
              <i className="rs-dot" />
              Bot　
              <i className="rs-dot repo" />
              AICoding
            </small>
          </div>
          <div className="rs-chart" aria-label="近七日任务数量">
            {days.map((d) => (
              <div
                role="img"
                key={d.key}
                aria-label={d.key + ' · ' + 'Bot ' + d.bot + ' · AICoding ' + (d.total - d.bot)}
              >
                <small>{d.total}</small>
                <i className="repo" style={{ height: (90 * (d.total - d.bot)) / max }} />
                <i style={{ height: (90 * d.bot) / max }} />
                <small>{d.key}</small>
              </div>
            ))}
          </div>
        </section>
        <section className="rs-card">
          <div className="rs-head">
            <h3>待我审核</h3>
            <Button onClick={() => go('reviews')}>
              查看全部
              <ArrowRight />
            </Button>
          </div>
          {review.length ? (
            review.slice(0, 3).map((t) => (
              <Button key={t.task_id} className="rs-line" onClick={() => open(t.task_id)}>
                <Mark bot={t.kind === 'bot'} />
                <span>
                  {title(t)}
                  <small>
                    第 {t.best_candidate?.round} 轮 · {points(t.best_candidate)}
                  </small>
                </span>
                <ArrowRight />
              </Button>
            ))
          ) : (
            <Hint>当前没有待审核的候选</Hint>
          )}
        </section>
      </div>
    </>
  );
}
function Workbench() {
  const [screen, set] = useState<Screen>({ tab: 'home' });
  const [tick, bump] = useState(0);
  const [filter, search] = useState('');
  const [kind, select] = useState('');
  const [bucket, filterState] = useState('');
  const [ids, pick] = useState<string[]>([]);
  const [page, jump] = useState(0);
  const { data, error } = useRead<Page<Task>>('tasks', tick, true, true);
  const caps = data?.capabilities;
  const rows = data?.items || [];
  const { tab, detail, draft } = screen;
  const refresh = () => bump((n) => n + 1);
  useEffect(() => {
    if (draft || !data || (!detail && !['home', 'tasks', 'reviews', 'experiments'].includes(tab))) return;
    const visible = detail ? rows.filter((t) => t.task_id === detail) : rows;
    const updating = visible.some(
      (t) => live(t.status) || ['pending', 'submitted', 'queued', 'upgrading', 'applying'].includes(state(t)),
    );
    if (!updating && (!detail || visible.length)) return;
    const id = window.setInterval(() => {
      if (!document.hidden) refresh();
    }, 15000);
    return () => window.clearInterval(id);
  }, [data, detail, draft, tab]);
  function go(to: string, selected = '') {
    set({ tab: to });
    search('');
    select('');
    filterState(selected);
    jump(0);
  }
  function edit(d: Draft) {
    set({ tab, draft: d });
  }
  function open(id: string) {
    set({ tab, detail: id });
  }
  function changed(id?: string) {
    refresh();
    if (id) open(id);
  }
  const back = () => set({ tab });
  const onHome = tab === 'home',
    compare = tab === 'experiments';
  const filtered = rows.filter(
    (t) =>
      (tab !== 'reviews' ||
        pending(t) ||
        t.review ||
        ['approve', 'reject'].includes(t.review_status) ||
        state(t) !== t.status) &&
      (!kind || t.kind === kind) &&
      (!bucket ||
        (bucket === 'live'
          ? live(t.status)
          : bucket === 'pending'
          ? pending(t)
          : bucket === 'delivered'
          ? ['draft', 'pr_created'].includes(state(t))
          : t.status === bucket)) &&
      [t.name, t.strategy_ref, t.task_id, t.bot_id].join(' ').toLowerCase().includes(filter.toLowerCase()),
  );
  const size = onHome ? 5 : 12;
  const start = Math.min(page, Math.max(0, Math.ceil(filtered.length / size) - 1)) * size;
  const visible = filtered.slice(start, start + size);
  if (!caps)
    return (
      <main className="rsi-workbench">
        <Hint loading error={error} />
        {error && <Button onClick={refresh}>重新加载</Button>}
      </main>
    );
  return (
    <main className="rsi-workbench">
      <div className="rs-wrap">
        <header className="rs-head">
          <div className="rs-brand">
            <span>
              <Sparkles />
            </span>
            <div>
              <h1>RSI 自主进化</h1>
              <small>{caps.operator ? 'Bot 与 AICoding' : 'Bot'} · 任务与评测管理</small>
            </div>
          </div>
          <div className="rs-actions">
            <Button aria-label="刷新" onClick={refresh}>
              <RefreshCw />
            </Button>
            {!draft && (
              <Button className="rs-primary" onClick={() => edit({})}>
                <Plus />
                发起进化
              </Button>
            )}
          </div>
        </header>
        {error && <Hint error={'任务列表刷新失败，保留上次结果。' + error} />}
        <nav className="rs-tabs" aria-label="进化管理">
          {Object.entries(menus)
            .filter(([key]) => caps.operator || !['datasets', 'strategies'].includes(key))
            .map(([key, label]) => (
              <Button key={key} aria-pressed={tab === key && !draft && !detail} onClick={() => go(key)}>
                {label}
              </Button>
            ))}
        </nav>
        {!!data.incomplete_chains && (
          <p className="rs-note">有 {data.incomplete_chains} 个任务缺少完整轮次，已暂时隐藏。请稍后刷新。</p>
        )}
        {data.next_cursor && (
          <p className="rs-note">
            仅展示最近 {rows.length} 项，合计 {data.total} 项。
          </p>
        )}
        {draft ? (
          <Editor
            {...draft}
            caps={caps}
            back={back}
            started={changed}
            saved={() => {
              refresh();
              go('configs');
            }}
          />
        ) : detail ? (
          <Detail key={detail} id={detail} refresh={tick} back={back} edit={edit} changed={changed} />
        ) : tab === 'configs' ? (
          <Presets edit={edit} refresh={tick} />
        ) : tab === 'datasets' ? (
          <Datasets caps={caps} refresh={tick} changed={refresh} edit={edit} />
        ) : ['strategies', 'bot/evaluation-profiles'].includes(tab) ? (
          <Catalog key={tab} path={tab} caps={caps} edit={edit} changed={refresh} refresh={tick} />
        ) : (
          <>
            {onHome && <Overview rows={rows} go={go} open={open} />}
            {compare && ids.length > 1 && <Compare refresh={tick} ids={ids} clear={() => pick([])} />}
            <section className="rs-card">
              <div className="rs-head">
                <h3>
                  <History />
                  {onHome ? '最近任务' : compare ? '选择 2 至 10 个任务' : menus[tab]}
                </h3>
                {onHome ? (
                  <Button onClick={() => go('tasks')}>
                    全部任务
                    <ArrowRight />
                  </Button>
                ) : (
                  <div className="rs-actions">
                    <label className="rs-search">
                      <Search />
                      <input
                        aria-label="搜索任务"
                        placeholder="搜索任务、Bot、策略"
                        value={filter}
                        onChange={(e) => {
                          search(e.target.value);
                          jump(0);
                        }}
                      />
                    </label>
                    {caps.operator && (
                      <Choice
                        label="任务类型"
                        value={kind}
                        onChange={(value) => {
                          select(value);
                          jump(0);
                        }}
                      >
                        <ChoiceItem value="">全部类型</ChoiceItem>
                        <ChoiceItem value="bot">Bot</ChoiceItem>
                        <ChoiceItem value="repo">AICoding</ChoiceItem>
                      </Choice>
                    )}
                    <Choice
                      label="任务状态"
                      value={bucket}
                      onChange={(value) => {
                        filterState(value);
                        jump(0);
                      }}
                    >
                      {Object.entries({
                        '': '全部状态',
                        live: '运行中',
                        pending: '待审核',
                        delivered: '已交付',
                        completed: '已完成',
                        failed: '失败',
                        cancelled: '已取消',
                        expired: '超时',
                      }).map(([k, v]) => (
                        <ChoiceItem key={k} value={k}>
                          {v}
                        </ChoiceItem>
                      ))}
                    </Choice>
                  </div>
                )}
              </div>
              {compare && (
                <p>
                  <GitCompare /> 按勾选顺序比较，第一项作为参照。已选 {ids.length} 项。
                </p>
              )}
              {visible.length ? (
                <div className="rs-scroll">
                  <table>
                    <thead>
                      <tr>
                        {compare && <th>选择</th>}
                        <th>任务 / 策略版本</th>
                        <th>状态</th>
                        <th>轮次</th>
                        <th>最佳通过</th>
                        <th>发起时间</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {visible.map((t) => (
                        <tr key={t.task_id}>
                          {compare && (
                            <td>
                              <input
                                aria-label={'选择 ' + title(t)}
                                type="checkbox"
                                checked={ids.includes(t.task_id)}
                                disabled={ids.length === 10 && !ids.includes(t.task_id)}
                                onChange={(e) =>
                                  pick(e.target.checked ? [...ids, t.task_id] : ids.filter((id) => id !== t.task_id))
                                }
                              />
                            </td>
                          )}
                          <td>
                            <Button className="rs-name" onClick={() => open(t.task_id)}>
                              <Mark bot={t.kind === 'bot'} />
                              <span>
                                <b>{title(t)}</b>
                                <small>{t.strategy_ref}</small>
                              </span>
                            </Button>
                          </td>
                          <td>
                            <Status value={state(t)} />
                          </td>
                          <td>
                            {t.round} / {t.max_rounds}
                          </td>
                          <td>{points(t.best_candidate)}</td>
                          <td>{when(t.started_at)}</td>
                          <td>
                            <Button onClick={() => open(t.task_id)}>
                              详情
                              <ArrowRight />
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Hint>{rows.length ? '没有符合条件的任务' : '还没有任务。选择「发起进化」开始第一次实验。'}</Hint>
              )}
              {!onHome && filtered.length > size && (
                <div className="rs-actions">
                  <Button disabled={!start} onClick={() => jump(start / size - 1)}>
                    上一页
                  </Button>
                  {start / size + 1} / {Math.ceil(filtered.length / size)}
                  <Button disabled={start + size >= filtered.length} onClick={() => jump(start / size + 1)}>
                    下一页
                  </Button>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
export default function RsiWorkbench() {
  return isRsiEnabled() ? (
    <Workbench />
  ) : (
    <main className="rsi-workbench">
      <Hint>当前环境未启用 RSI 管理入口。</Hint>
    </main>
  );
}
