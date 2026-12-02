import { EvalFileInput } from '@/components/BotWorkshop/ServiceBotEvaluation/EvalFileInput';
import { EvaluationHistoryCard } from '@/components/BotWorkshop/ServiceBotEvaluation/EvaluationHistoryCard';
import { EvaluationSubmissionCard } from '@/components/BotWorkshop/ServiceBotEvaluation/EvaluationSubmissionCard';
import { RestartEvaluationPanel } from '@/components/BotWorkshop/ServiceBotEvaluation/RestartEvaluationPanel';
import { evaluationStatusLabel } from '@/components/BotWorkshop/ServiceBotEvaluation/evaluationStatus';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Empty } from '@/components/ui/Empty';
import { Segmented } from '@/components/ui/Segmented';
import { Spin } from '@/components/ui/Spin';
import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { useServiceBotEval } from '@/hooks/useServiceBotEval';
import { history, useParams, useSearchParams } from '@umijs/max';
import {
  formatFileSize,
  MAX_TOTAL_FILE_BYTES,
  REPORT_MAX_FILE_COUNT,
  SAMPLE_MAX_FILE_COUNT,
  validateEvalUploadFiles,
} from './evalFilesValidation';
import { RefreshCw } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

type EvalTab = 'simple_cert_submit' | 'restart_eval' | 'eval_history';

const resolveEvalTab = (value: string | null): EvalTab => {
  if (value === 'simple_cert_submit' || value === 'restart_eval' || value === 'eval_history') return value;
  return 'simple_cert_submit';
};
const EvaluationPage: React.FC = () => {
  const params = useParams();
  const [searchParams] = useSearchParams();
  const botId = params.botId ?? '';
  const botVersion = params.botVersion ?? '';
  const ownerId = searchParams.get('owner_id') ?? undefined;
  const requestIdentity = useBotWorkshopRequestIdentity();
  const evaluation = useServiceBotEval(botId, botVersion, ownerId, requestIdentity.ready);
  const detail = evaluation.detail as Record<string, any> | undefined;
  const tabs = detail?.tabs as
    | Record<string, { enabled?: boolean; visible?: boolean; visible_reason?: string }>
    | undefined;
  const certState = detail?.cert_state as Record<string, unknown> | undefined;
  const initialTab = resolveEvalTab(searchParams.get('tab'));
  const [activeTab, setActiveTab] = useState<EvalTab>(initialTab);
  const [sampleFiles, setSampleFiles] = useState<File[]>();
  const [reportFile, setReportFile] = useState<File>();

  const options = useMemo(() => {
    const tabOptions: Array<{ value: EvalTab; label: string }> = [
      { value: 'simple_cert_submit', label: '评测数据上报认证' },
      { value: 'restart_eval', label: '重新发起评测' },
      { value: 'eval_history', label: '历史评测记录' },
    ];
    return tabOptions.filter((option) => {
      if (option.value === 'simple_cert_submit') return tabs?.simple_cert_submit?.visible !== false;
      if (option.value === 'restart_eval') return tabs?.restart_eval?.visible !== false;
      return true;
    });
  }, [tabs]);

  const effectiveTab = options.some((option) => option.value === activeTab)
    ? activeTab
    : options[0]?.value ?? 'eval_history';

  const uploadValidation = useMemo(
    () => validateEvalUploadFiles(sampleFiles, reportFile),
    [sampleFiles, reportFile],
  );
  const hasUploadValidationErrors = Boolean(
    uploadValidation.sampleError || uploadValidation.reportError || uploadValidation.totalError,
  );
  const uploadFileCount = (sampleFiles?.length ?? 0) + (reportFile ? 1 : 0);
  const uploadTotalBytes = useMemo(
    () => [...(sampleFiles ?? []), ...(reportFile ? [reportFile] : [])]
      .reduce((sum, file) => sum + file.size, 0),
    [sampleFiles, reportFile],
  );
  const hasSimpleFiles = Boolean(
    sampleFiles?.length && reportFile && !hasUploadValidationErrors,
  );
  const uploadLocked = evaluation.submitting || evaluation.isSubmissionProcessing;
  const ownerPermission = detail?.owner_permission as { operable?: boolean } | undefined;

  const removeSampleFile = (file: File) => {
    if (uploadLocked) return;
    setSampleFiles((current) => current?.filter((item) => item !== file));
  };

  useEffect(() => {
    if (evaluation.submission?.task_status?.toUpperCase() !== 'SUCCESS') return;
    setSampleFiles(undefined);
    setReportFile(undefined);
  }, [evaluation.submission?.task_status]);

  const submitSimple = async () => {
    if (evaluation.isSubmissionProcessing) return;

    const validation = validateEvalUploadFiles(sampleFiles, reportFile);
    if (validation.sampleError || validation.reportError || validation.totalError) return;
    if (!sampleFiles?.length || !reportFile) return;
    await evaluation.submit(sampleFiles, [reportFile], 'manual_simple_cert');
  };

  const certStatus = String(certState?.cert_status ?? '');
  const certResult = certState?.cert_result as string | null | undefined;

  if (requestIdentity.loading) {
    return (
      <main className="app-scrollbar h-full overflow-y-auto bg-page-canvas">
        <div className="flex h-full items-center justify-center">
          <Spin tip="正在获取当前用户身份…" />
        </div>
      </main>
    );
  }

  if (!requestIdentity.ready) {
    return (
      <main className="app-scrollbar h-full overflow-y-auto bg-page-canvas">
        <div className="flex h-full items-center justify-center px-6">
          <Empty
            title="无法加载用户身份"
            description={requestIdentity.error ?? '当前用户身份不可用'}
            action={<Button onClick={() => history.push('/bot-workshop')}>返回 Bot 管理</Button>}
          />
        </div>
      </main>
    );
  }

  return (
    <main className="app-scrollbar h-full overflow-y-auto bg-page-canvas">
      <div className="w-full p-5 sm:p-6">
        <Button variant="link" onClick={() => history.push('/bot-workshop')}>
          ← 返回 Bot 管理
        </Button>
        <Card className="mt-4">
          <CardHeader>
            <div>
              <CardTitle>评测详情</CardTitle>
              <p className="mt-1 text-xs text-muted-foreground">
                提供评测数据上报认证、重新发起评测和历史评测记录入口。
              </p>
            </div>
            <Badge tone={certResult?.toUpperCase() === 'PASS' ? 'success' : 'neutral'}>
              {certResult
                ? evaluationStatusLabel(certResult)
                : certStatus
                ? evaluationStatusLabel(certStatus)
                : '未认证'}
            </Badge>
          </CardHeader>
          <CardContent>
            {evaluation.loading ? (
              <Spin tip="加载评测详情…" />
            ) : (
              <>
                <div className="grid gap-3 rounded-lg bg-muted/40 p-4 text-xs md:grid-cols-4">
                  <div>
                    <p className="font-medium text-muted-foreground">Bot ID</p>
                    <p className="mt-1 truncate font-medium text-foreground">{botId || '—'}</p>
                  </div>
                  <div>
                    <p className="font-medium text-muted-foreground">Bot Version</p>
                    <p className="mt-1 font-medium text-foreground">{botVersion || '—'}</p>
                  </div>
                  <div>
                    <p className="font-medium text-muted-foreground">认证摘要</p>
                    <p className="mt-1 line-clamp-2 font-medium text-foreground">
                      {String(certState?.cert_summary ?? certState?.gateway_status ?? '暂无认证结论')}
                    </p>
                  </div>
                  <div className="flex items-end justify-start md:justify-end">
                    <Button
                      variant="secondary"
                      size="sm"
                      leftIcon={<RefreshCw className="size-3.5" />}
                      onClick={() => void evaluation.sync()}
                    >
                      同步认证状态
                    </Button>
                  </div>
                </div>
                {evaluation.actionError ? (
                  <p className="mt-3 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
                    {evaluation.actionError}
                  </p>
                ) : null}
                <div className="mt-4">
                  <Segmented<EvalTab>
                    value={effectiveTab}
                    options={options}
                    onChange={setActiveTab}
                    className="w-full max-w-3xl"
                    activeOptionClassName="text-primary"
                  />
                </div>
                <div className="mt-4 rounded-lg border border-border p-4">
                  {effectiveTab === 'simple_cert_submit' ? (
                    <div className="space-y-4">
                      <p className="m-0 text-xs text-muted-foreground">
                        已有评测样本集和结果报告时，可直接上传并提交认证审核。
                      </p>
                      <div className="grid gap-3 md:grid-cols-2">
                        <EvalFileInput
                          label="评测样本集"
                          accept=".jsonl,.csv,.xls,.xlsx"
                          supportedFileTypes="JSONL、CSV、Excel"
                          hint={`支持一次选择多个文件；最多${SAMPLE_MAX_FILE_COUNT}个文件，单文件≤24MiB`}
                          disabled={uploadLocked}
                          error={uploadValidation.sampleError}
                          files={sampleFiles}
                          maxFiles={SAMPLE_MAX_FILE_COUNT}
                          multiple
                          onFilesSelect={setSampleFiles}
                          onFileRemove={removeSampleFile}
                        />
                        <EvalFileInput
                          label="评测结果报告"
                          accept=".html,.htm,.md,.markdown,.json,.txt,.pdf,.xls,.xlsx,.doc,.docx"
                          supportedFileTypes="HTML、Markdown、JSON、TXT、PDF、Excel、Word"
                          hint={`仅支持${REPORT_MAX_FILE_COUNT}个文件，单文件≤24MiB`}
                          disabled={uploadLocked}
                          error={uploadValidation.reportError}
                          file={reportFile}
                          maxFiles={REPORT_MAX_FILE_COUNT}
                          onSelect={setReportFile}
                          onFileRemove={() => {
                            if (uploadLocked) return;
                            setReportFile(undefined);
                          }}
                        />
                      </div>
                      {uploadValidation.totalError ? (
                        <p className="m-0 text-xs leading-5 text-destructive" role="alert">
                          {uploadValidation.totalError}
                        </p>
                      ) : null}
                      {uploadFileCount ? (
                        <p className="m-0 text-xs text-muted-foreground">
                          将上传 {uploadFileCount} 个文件，合计 {formatFileSize(uploadTotalBytes)} / {formatFileSize(MAX_TOTAL_FILE_BYTES)}
                        </p>
                      ) : null}
                      <div className="flex flex-wrap items-center justify-end gap-2">
                        {evaluation.isSubmissionProcessing ? (
                          <span className="text-xs text-muted-foreground">
                            当前认证仍在处理中，完成后可再次提交
                          </span>
                        ) : null}
                        <Button
                          onClick={() => void submitSimple()}
                          disabled={!hasSimpleFiles || uploadLocked}
                        >
                          {evaluation.submitting
                            ? '提交中…'
                            : evaluation.isSubmissionProcessing
                            ? '认证处理中…'
                            : '提交认证审核'}
                        </Button>
                      </div>
                    </div>
                  ) : effectiveTab === 'restart_eval' ? (
                    <RestartEvaluationPanel
                      botId={botId}
                      botVersion={botVersion}
                      ownerId={ownerId}
                      enabled={!evaluation.loading}
                      canStart={Boolean(ownerPermission?.operable)}
                      onFinished={() => void evaluation.reload()}
                      onViewHistory={() => setActiveTab('eval_history')}
                    />
                  ) : (
                    <EvaluationHistoryCard
                      currentRelease={evaluation.history?.current_release}
                      records={evaluation.history?.records}
                    />
                  )}
                </div>
                <EvaluationSubmissionCard submission={evaluation.submission} />
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </main>
  );
};

export default EvaluationPage;
