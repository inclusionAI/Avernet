import { Points } from '@/tracking/points';
import { TrackExpo } from '@/tracking/TrackExpo';
import { history, useLocation } from '@umijs/max';
import { useEffect, useRef, useState } from 'react';
import DomainList from './DomainList';
import RecoveryWorkspace from './Recovery';
import { EvolutionModeSwitch, EvolutionTabs, sessionRecoveryEnabled } from './shared';
import TaskList from './TaskList';
import { TaskTypePicker } from './TaskTypePicker';
import { useEvolutionContext } from './useEvolutionContext';
import VersionList from './VersionList';

const recoverySpaceQueryKeys = ['recoveryBot', 'recoveryEnv', 'recoveryBotName', 'recoveryPage', 'recoveryTaskId', 'recoveryRecordId'];

function EvolutionFactoryContent({ context, recoveryScopeChanging }: {
  context: ReturnType<typeof useEvolutionContext>;
  recoveryScopeChanging: boolean;
}) {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const selectedTab = params.get('openMonitoringSettings') === '1' ? 'recovery' : params.get('tab');
  const recoveryEnabled = sessionRecoveryEnabled();
  const tab =
    selectedTab === 'versions' || selectedTab === 'templates' || (selectedTab === 'recovery' && recoveryEnabled)
      ? selectedTab
      : 'tasks';
  const [open, setOpen] = useState(false);
  return (
    <main className="app-scrollbar h-full overflow-y-auto bg-background p-5">
      {recoveryEnabled ? (
        <header className="mb-5 space-y-3">
          <h1 className="m-0 text-2xl font-semibold leading-8 text-foreground">智能进化</h1>
          <EvolutionModeSwitch tab={tab} />
        </header>
      ) : (
        <header className="mb-5 flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <h1 className="m-0 text-2xl font-semibold leading-8 text-foreground">智能进化</h1>
          <p className="m-0 text-[13px] leading-[22px] text-muted-foreground">
            围绕 Bot 的真实运行数据完成「诊断 → 优化 → 验证」的进化闭环
          </p>
        </header>
      )}
      <section className="relative min-w-0">
        <EvolutionTabs tab={tab} className="mb-5" />
        {tab === 'tasks' ? (
          <TaskList onCreate={() => setOpen(true)} />
        ) : tab === 'templates' ? (
          <>
            <TrackExpo point={Points.evolution.entryCardsExpo} />
            <DomainList />
          </>
        ) : tab === 'recovery' ? (
          <RecoveryWorkspace
            spaceId={context.spaceId}
            ready={context.ready}
            loading={context.loading || recoveryScopeChanging}
            error={context.error}
          />
        ) : (
          <VersionList />
        )}
      </section>
      <TaskTypePicker open={open} onOpenChange={setOpen} />
    </main>
  );
}

export default function EvolutionFactory() {
  const context = useEvolutionContext();
  const location = useLocation();
  const previousSpace = useRef<string>();
  const spaceId = context.ready && context.spaceId ? String(context.spaceId) : undefined;
  const params = new URLSearchParams(location.search);
  const recoveryScopeChanging = Boolean(spaceId && previousSpace.current && previousSpace.current !== spaceId
    && recoverySpaceQueryKeys.some(key => params.has(key)));
  useEffect(() => {
    if (!spaceId) return;
    if (recoveryScopeChanging) {
      const next = new URLSearchParams(location.search);
      for (const key of recoverySpaceQueryKeys) next.delete(key);
      const search = next.toString();
      history.replace(`${location.pathname}${search ? `?${search}` : ''}${location.hash || ''}`);
      return;
    }
    previousSpace.current = spaceId;
  }, [spaceId, recoveryScopeChanging, location.pathname, location.search, location.hash]);
  return <EvolutionFactoryContent key={context.key} context={context} recoveryScopeChanging={recoveryScopeChanging} />;
}
