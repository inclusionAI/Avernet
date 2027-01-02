import type { ReactNode } from 'react'

export type WorkspaceView = 'dashboard' | 'workbench' | 'todo-admin' | 'overview' | 'compression' | 'compression-experiment' | 'diagnosis' | 'remedies' | 'editor' | 'management' | 'guardian-rsi' | 'guardian-rsi-global'

type WorkspaceIcon = WorkspaceView
type NavItem = { key: WorkspaceView; label: string; icon: WorkspaceIcon; count?: number }

interface SidebarProps {
  guardianRsiEnabled?: boolean
  activeView: WorkspaceView
  onViewChange: (view: WorkspaceView) => void
  isAdmin: boolean
  isBenchAdmin?: boolean
  hasWorkflow: boolean
  counts?: { diagnosis?: number; remedies?: number }
  compact?: boolean
}

function NavIcon({ name }: { name: WorkspaceIcon }) {
  const paths: Record<WorkspaceIcon, ReactNode> = {
    dashboard: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></>,
    workbench: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M3 14h5l2 3h4l2-3h5" /></>,
    'todo-admin': <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="m6 9 1 1 2-2m2 1h6m-11 6 1 1 2-2m2 1h6" /></>,
    overview: <><path d="M4 17V7" /><path d="M4 17h16" /><path d="m7 13 3-3 3 2 5-6" /><path d="M15 6h3v3" /></>,
    compression: <><path d="M4 6h16" /><path d="M4 12h16" /><path d="M4 18h16" /><circle cx="8" cy="6" r="1.5" /><circle cx="15" cy="12" r="1.5" /><circle cx="11" cy="18" r="1.5" /></>,
    'compression-experiment': <><path d="M5 4h14v16H5z" /><path d="M8 8h8M8 12h8M8 16h5" /></>,
    diagnosis: <><circle cx="12" cy="12" r="9" /><path d="M12 7v6" /><path d="M12 17h.01" /></>,
    remedies: <><path d="m12 3 8 4.5-8 4.5-8-4.5L12 3Z" /><path d="m4 12 8 4.5 8-4.5" /><path d="m4 16.5 8 4.5 8-4.5" /></>,
    editor: <><path d="m8 9-3 3 3 3" /><path d="m16 9 3 3-3 3" /><path d="m14 5-4 14" /></>,
    management: <><path d="M4 7h10" /><path d="M18 7h2" /><circle cx="16" cy="7" r="2" /><path d="M4 17h2" /><path d="M10 17h10" /><circle cx="8" cy="17" r="2" /></>,
    'guardian-rsi': <><path d="M12 3 20 7v5c0 4.5-3.1 7.7-8 9-4.9-1.3-8-4.5-8-9V7l8-4Z" /><path d="M12 8v4l2.5 2.5" /><circle cx="12" cy="12" r=".8" /></>,
    'guardian-rsi-global': <><path d="M12 3 20 7v5c0 4.5-3.1 7.7-8 9-4.9-1.3-8-4.5-8-9V7l8-4Z" /><path d="M8 12h8M12 8v8" /></>,
  }
  return <svg aria-hidden="true" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" viewBox="0 0 24 24">{paths[name]}</svg>
}

function NavButton({ item, active, onClick, compact = false }: { item: NavItem; active: boolean; onClick: () => void; compact?: boolean }) {
  const accessibleName = item.count == null ? item.label : `${item.label} ${item.count}`
  return <button type="button" onClick={onClick} aria-label={accessibleName} title={compact ? accessibleName : undefined} aria-current={active ? 'page' : undefined} className={`group relative flex w-full items-center ${compact ? 'justify-center gap-0' : 'gap-3'} overflow-hidden rounded-lg px-3 py-2 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/30 ${active ? 'bg-primary/10 font-semibold text-primary' : 'text-slate-600 hover:bg-slate-100 hover:text-slate-950'}`}>
    {active && <span aria-hidden="true" className="absolute inset-y-2 left-0 w-0.5 rounded-r-full bg-primary" />}
    <span className={`flex h-7 w-7 items-center justify-center rounded-lg transition-colors ${active ? 'bg-primary/15 text-primary' : 'text-slate-400 group-hover:bg-card group-hover:text-slate-600'}`}><NavIcon name={item.icon} /></span>
    <span className={compact ? 'sr-only' : 'min-w-0 flex-1 truncate'}>{item.label}</span>
    {item.count != null && !compact && <span className={`min-w-5 rounded-full px-1.5 py-0.5 text-center text-[10px] font-semibold tabular-nums ${active ? 'bg-primary/15 text-primary' : 'bg-slate-100 text-slate-500'}`}>{item.count}</span>}
  </button>
}

export default function Sidebar({ guardianRsiEnabled = true, activeView, onViewChange, isAdmin, isBenchAdmin = false, hasWorkflow, counts, compact = false }: SidebarProps) {
  const analysisItems: NavItem[] = [
    { key: 'overview', label: '运行概览', icon: 'overview' },
    { key: 'compression', label: '上下文压缩', icon: 'compression' },
    { key: 'diagnosis', label: '问题与优化', icon: 'diagnosis', count: counts?.diagnosis },
    { key: 'remedies', label: '可复用经验', icon: 'remedies', count: counts?.remedies },
  ]
  if (guardianRsiEnabled) analysisItems.push({ key: 'guardian-rsi', label: 'Guardian RSI', icon: 'guardian-rsi' })
  const configItems: NavItem[] = [
    { key: 'editor', label: '编辑器', icon: 'editor' },
    { key: 'management', label: '管理设置', icon: 'management' },
  ]

  return <aside className={`flex h-full ${compact ? 'w-[68px]' : 'w-[264px]'} shrink-0 flex-col border-r border-border bg-card`} aria-label="任务护航导航">
    <div className={`border-b border-border ${compact ? 'px-3' : 'px-4'} py-4`}>
      <div className="flex items-center gap-3">
        <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-950 text-base text-primary-foreground shadow-sm">✦</span>
        <div className={compact ? 'sr-only' : undefined}><h2 className="text-sm font-semibold tracking-tight text-slate-950">任务护航</h2><p className="mt-0.5 text-[10px] uppercase tracking-[0.16em] text-slate-400">TASK GUARD</p></div>
      </div>
    </div>
    <div className={`relative min-h-0 flex-1 overflow-y-auto ${compact ? 'px-2' : 'px-3'} py-4`}>
      <div className="mb-5">
        <p className={compact ? 'sr-only' : 'mb-1.5 px-3 text-[10px] font-medium uppercase tracking-[0.16em] text-muted-foreground'}>全局</p>
        {isAdmin && <NavButton compact={compact} item={{ key: 'dashboard', label: '数据大盘', icon: 'dashboard' }} active={activeView === 'dashboard'} onClick={() => onViewChange('dashboard')} />}
        <NavButton compact={compact} item={{ key: 'workbench', label: '工作台', icon: 'workbench' }} active={activeView === 'workbench'} onClick={() => onViewChange('workbench')} />
        {isAdmin && <NavButton compact={compact} item={{ key: 'todo-admin', label: '待办管理', icon: 'todo-admin' }} active={activeView === 'todo-admin'} onClick={() => onViewChange('todo-admin')} />}
        {guardianRsiEnabled && isAdmin && <NavButton compact={compact} item={{ key: 'guardian-rsi-global', label: 'Guardian RSI 全局', icon: 'guardian-rsi-global' }} active={activeView === 'guardian-rsi-global'} onClick={() => onViewChange('guardian-rsi-global')} />}
        {(isAdmin || isBenchAdmin) && <NavButton compact={compact} item={{ key: 'compression-experiment', label: '上下文压缩实验', icon: 'compression-experiment' }} active={activeView === 'compression-experiment'} onClick={() => onViewChange('compression-experiment')} />}
      </div>

      {hasWorkflow && <><div className="mb-5"><p className={compact ? 'sr-only' : 'mb-1.5 px-3 text-[10px] font-medium uppercase tracking-[0.16em] text-muted-foreground'}>分析与改进</p><div className="space-y-0.5">{analysisItems.map((item) => <NavButton compact={compact} key={item.key} item={item} active={activeView === item.key} onClick={() => onViewChange(item.key)} />)}</div></div><div><p className={compact ? 'sr-only' : 'mb-1.5 px-3 text-[10px] font-medium uppercase tracking-[0.16em] text-muted-foreground'}>工作流配置</p><div className="space-y-0.5">{configItems.map((item) => <NavButton compact={compact} key={item.key} item={item} active={activeView === item.key} onClick={() => onViewChange(item.key)} />)}</div></div></>}
    </div>
  </aside>
}
