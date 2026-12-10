import type { WorkflowApprovalDetail } from '@/domain/workflowApproval';

/** Read-only fallback: section action/custom-value semantics stay with the full approval page. */
export function ApprovalCardDetails({ data }: { data: WorkflowApprovalDetail }) {
  return (
    <div className="space-y-3">
      {data.cardFields.length ? (
        <dl className="divide-y divide-border rounded-lg border border-border">
          {data.cardFields.map((field, index) => (
            <div key={index} className="grid grid-cols-[minmax(0,1fr)_minmax(0,2fr)] gap-3 px-3 py-2 text-xs">
              <dt className="break-words text-muted-foreground">{field.label}</dt>
              <dd className="whitespace-pre-wrap break-words text-foreground">{field.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {data.sections?.length ? (
        <div className="space-y-2 rounded-lg border border-border bg-muted/30 p-3">
          <p className="text-xs text-muted-foreground">
            此审批包含复杂交互。请从原审批通知打开完整审批页操作，此卡不提交不完整的审批结果。
          </p>
          <details className="text-xs">
            <summary className="cursor-pointer rounded text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              查看审批详情
            </summary>
            <div className="mt-3 space-y-3">
              {data.sections.map((section) => (
                <section key={section.id} className="space-y-2">
                  <h4 className="font-medium">{section.title}</h4>
                  {section.description ? (
                    <p className="whitespace-pre-wrap text-muted-foreground">{section.description}</p>
                  ) : null}
                  {section.fields.map((field) => (
                    <div key={field.id} className="space-y-1 rounded border border-border bg-card p-2">
                      <p className="font-medium">{field.label}</p>
                      {field.expected !== undefined ? (
                        <p className="whitespace-pre-wrap break-words text-muted-foreground">
                          <span>{field.expectedLabel || '推荐值'}</span>：<span>{field.expected}</span>
                        </p>
                      ) : null}
                      {field.actual !== undefined ? (
                        <p className="whitespace-pre-wrap break-words">
                          <span>{field.actualLabel || '当前值'}</span>：<span>{field.actual}</span>
                        </p>
                      ) : null}
                      {field.actions?.length ? (
                        <p className="text-muted-foreground">
                          可用操作：{field.actions.map((action) => action.label).join('、')}（请在完整审批页选择）
                        </p>
                      ) : null}
                    </div>
                  ))}
                </section>
              ))}
            </div>
          </details>
        </div>
      ) : null}
      {data.note || data.comment ? (
        <div className="space-y-1 text-xs">
          <p className="font-medium text-muted-foreground">后端审批备注</p>
          <p className="whitespace-pre-wrap break-words">{data.note || data.comment}</p>
        </div>
      ) : null}
    </div>
  );
}
