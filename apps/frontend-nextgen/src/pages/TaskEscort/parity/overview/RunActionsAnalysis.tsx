import { Button, Empty, OverviewSelect, ReadFeedback } from './OverviewShared';
import type { RunActionsState } from '@/hooks/taskEscortParity/useRunActions';
import { useRunActionAnalysis } from '@/hooks/taskEscortParity/useRunActionAnalysis';
import type { useRunActionResources } from '@/hooks/taskEscortParity/useRunActionResources';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useState } from 'react';

type Resources = ReturnType<typeof useRunActionResources>;
export function RunActionsAnalysis({ context, actions, resources }: { context: TaskEscortParityContext; actions: RunActionsState; resources: Resources }) {
  const { selection, attempt } = actions;
  const [selectedBot, setSelectedBot] = useState('');
  const bots = resources.bots.data?.bots ?? [];
  const identity = (bot: (typeof bots)[number]) => JSON.stringify([bot.botId, bot.env ?? '']);
  const defaultBot = bots.find((bot) => bot.botId === selection?.run.botId) ?? bots[0];
  const botKey = selectedBot || (defaultBot ? identity(defaultBot) : '');
  const bot = bots.find((item) => identity(item) === botKey);
  const receipt = attempt?.analysis;
  const result = useRunActionAnalysis(resources.scope, resources.capabilities.data?.canView === true, receipt?.analysisId ?? undefined, receipt?.status, receipt?.taskId, receipt?.stepId);
  const canAnalyze = resources.capabilities.data?.canAnalyze === true;
  return (
    <div className="space-y-4">
      <ReadFeedback state={resources.bots} label="可分析 Bot" />
      {resources.bots.data && (bots.length ? (
        <OverviewSelect label="分析 Bot" value={botKey} onChange={setSelectedBot} options={bots.map((bot) => [identity(bot), `${bot.botName || bot.botId}${bot.env ? ` · ${bot.env}` : ''}`])} />
      ) : <Empty compact title="没有可用于分析的 Bot" description="请确认当前工作流的 Bot 访问权限后重试。" />)}
      {!canAnalyze && resources.capabilities.data && <p className="text-xs text-muted-foreground">{resources.capabilities.data.reasons.analyze || '当前会话不能发起分析。'}</p>}
      <Button disabled={!canAnalyze || resources.capabilities.loading || !!resources.capabilities.error || !bot || resources.bots.loading || !!resources.bots.error || actions.pending || !!attempt?.locked} onClick={() => { if (bot) void actions.dispatch({ botId: bot.botId, ...(bot.env ? { botEnv: bot.env } : {}) }); }}>
        {actions.pending ? '提交分析中…' : '确认发起分析'}
      </Button>
      <section aria-label="本次运行分析结果" className="space-y-3 rounded-lg border border-border p-3">
        <h3 className="text-sm font-medium">实际分析状态与结果</h3>
        <ReadFeedback state={{ ...result, refresh: result.refresh }} label="分析状态" />
        {result.progress?.progress?.message && <p role="status" className="text-xs text-muted-foreground">{result.progress.progress.message}</p>}
        {result.analysis ? (
          <>
            <p className="text-xs text-muted-foreground">状态：{result.analysis.status} · 分析 ID：{result.analysis.analysisId}</p>
            {(['facts', 'inferences', 'unknowns'] as const).map((key) => (
              <section key={key}>
                <h4 className="text-xs font-medium">{{ facts: '事实', inferences: '推断', unknowns: '待确认' }[key]}</h4>
                {result.analysis![key].length ? <ul className="mt-1 list-inside list-disc space-y-1 text-xs text-muted-foreground">{result.analysis![key].map((text, index) => <li key={index} className="whitespace-pre-wrap break-words">{text}</li>)}</ul> : <p className="mt-1 text-xs text-muted-foreground">接口未提供</p>}
              </section>
            ))}
            {result.analysis.errorCode && <p role="alert" className="text-xs text-destructive">分析失败：{result.analysis.errorCode}</p>}
          </>
        ) : !result.loading && !result.error && <p className="text-xs text-muted-foreground">尚无匹配的分析结果；请求受理不代表分析已完成。</p>}
        <Button size="sm" variant="outline" disabled={result.loading} onClick={result.refresh}>刷新分析结果</Button>
      </section>
      <Button variant="outline" disabled={actions.pending} onClick={() => { if (!selection) return; actions.close(); context.navigate('issues', { ...context.query, workflowId: context.workflowId, runId: selection.run.id, analysisId: result.analysis?.analysisId ?? receipt?.analysisId ?? undefined, issueSignature: undefined, repairTaskId: undefined }); }}>
        查看此运行的问题与修复建议
      </Button>
      <p className="text-xs text-muted-foreground">修复建议需另行审阅；此处未保存或部署任何修复。</p>
    </div>
  );
}
