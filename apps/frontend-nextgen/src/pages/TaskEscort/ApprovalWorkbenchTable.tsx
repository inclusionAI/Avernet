import { Button } from '@/components/ui';
import type { ApprovalItem } from '@/domain/approvalWorkbench';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { ArrowRight, Copy } from 'lucide-react';
import { useState } from 'react';
import { ApprovalPeople, ApprovalSnapshot, ApprovalStatus, approvalTime } from './ApprovalWorkbenchFields';

export function ApprovalWorkbenchTable({
  items,
  role,
  onOpen,
}: {
  items: ApprovalItem[];
  role: 'approver' | 'notifier';
  onOpen: (id: number) => void;
}) {
  const [copyError, setCopyError] = useState<string | null>(null);
  const [copied, setCopied] = useState<number | null>(null);
  const copyLink = async (item: ApprovalItem) => {
    setCopyError(null);
    setCopied(null);
    try {
      const url = new URL(TASK_ESCORT_PATH, window.location.origin);
      url.searchParams.set('view', 'workbench');
      url.searchParams.set('tab', 'workbench');
      url.searchParams.set('approvalId', String(item.cardId));
      url.searchParams.delete('productNavigation');
      url.searchParams.delete('demo');
      await navigator.clipboard.writeText(url.toString());
      setCopied(item.cardId);
    } catch {
      setCopyError('链接复制失败，请打开详情后复制浏览器地址。');
    }
  };
  return (
    <>
      <div className="approval-workbench-table-scroll overflow-x-auto">
        <table className="approval-workbench-table w-full text-left text-xs">
          <caption className="sr-only">审批工作台查询结果</caption>
          <thead className="border-y border-border bg-muted/40 text-muted-foreground">
            <tr>
              {[
                '工作流',
                '审批内容',
                '输入快照',
                '审批人',
                '通知人',
                '创建时间',
                role === 'approver' ? '个人 / 任务状态' : '任务状态',
                '操作',
              ].map((label) => (
                <th key={label} scope="col" className="px-4 py-3 font-medium">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {items.map((item) => (
              <tr key={item.cardId} className="align-top hover:bg-muted/20">
                <td className="px-4 py-4">
                  <p className="font-medium text-foreground">{item.workflowTitle || '工作流名称未记录'}</p>
                  <p className="mt-1 break-all font-mono text-muted-foreground">{item.workflowId}</p>
                </td>
                <td className="px-4 py-4">
                  <p className="whitespace-pre-wrap break-words leading-5">{item.message ?? '审批内容未记录'}</p>
                  <p className="mt-2 font-mono text-muted-foreground">
                    #{item.cardId} · {item.nodeId}
                  </p>
                </td>
                <td className="space-y-2 px-4 py-4">
                  <ApprovalSnapshot label="运行参数" value={item.paramsJson} />
                  <ApprovalSnapshot label="工作流输入" value={item.inputJson} />
                  {item.inputSnapshotAt !== null && (
                    <p className="text-muted-foreground">采集于 {approvalTime(item.inputSnapshotAt)}</p>
                  )}
                </td>
                <td className="px-4 py-4">
                  <ApprovalPeople ids={item.approverIds} names={item.approverNames} />
                </td>
                <td className="px-4 py-4">
                  <ApprovalPeople ids={item.notificationIds} names={item.notificationNames} />
                </td>
                <td className="whitespace-nowrap px-4 py-4 tabular-nums text-muted-foreground">
                  {approvalTime(item.createdAt)}
                </td>
                <td className="space-y-2 px-4 py-4">
                  {role === 'approver' && (
                    <div className="space-y-1">
                      <p className="text-muted-foreground">个人</p>
                      {item.matchedApprovers?.length ? (
                        <ul className="space-y-1">
                          {item.matchedApprovers.map((person) => (
                            <li key={person.empId} className="flex flex-wrap items-center gap-1">
                              <span className="font-mono text-muted-foreground">{person.empId}</span>
                              <ApprovalStatus
                                status={person.personalStatus}
                                pendingUnconfirmed={item.actionability === 'unknown'}
                              />
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <ApprovalStatus
                          status={item.personalStatus}
                          pendingUnconfirmed={item.actionability === 'unknown'}
                        />
                      )}
                    </div>
                  )}
                  <div className="space-y-1">
                    <p className="text-muted-foreground">任务</p>
                    <ApprovalStatus status={item.taskStatus} pendingUnconfirmed={item.actionability === 'unknown'} />
                  </div>
                </td>
                <td className="px-4 py-4">
                  <div className="flex flex-col items-start gap-2">
                    <Button
                      size="sm"
                      variant={item.canAct === true ? 'default' : 'outline'}
                      onClick={() => onOpen(item.cardId)}
                      aria-label={`${item.canAct === true ? '进行审批' : '查看详情'} #${item.cardId}`}
                    >
                      {item.canAct === true ? '进行审批' : '查看详情'}
                      <ArrowRight className="size-3.5" aria-hidden />
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => void copyLink(item)}
                      aria-label={`复制审批 #${item.cardId} 链接`}
                    >
                      <Copy className="size-3.5" aria-hidden />
                      {copied === item.cardId ? '已复制' : '复制链接'}
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {copyError && (
        <p role="alert" className="px-4 py-2 text-xs text-destructive">
          {copyError}
        </p>
      )}
      {copied !== null && (
        <p role="status" className="sr-only">
          审批 #{copied} 的链接已复制
        </p>
      )}
    </>
  );
}
