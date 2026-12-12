import { Button, Textarea } from '@/components/ui';
import type { ApprovalSection, ApprovalSelection } from '@/domain/approvalWorkbench';
import type { Dispatch, SetStateAction } from 'react';

const accents: Record<NonNullable<ApprovalSection['style']>, string> = {
  default: 'border-l-primary',
  info: 'border-l-primary',
  warning: 'border-l-warning',
  danger: 'border-l-destructive',
  success: 'border-l-success',
};

export function ApprovalWorkbenchSections({
  sections,
  selection,
  setSelection,
  canAct,
  disabled,
}: {
  sections: ApprovalSection[];
  selection: ApprovalSelection;
  setSelection: Dispatch<SetStateAction<ApprovalSelection>>;
  canAct: boolean;
  disabled: boolean;
}) {
  const choose = (sectionId: string, fieldId: string, action: string, value?: string) => {
    setSelection((current) => {
      const previous = Object.prototype.hasOwnProperty.call(current, sectionId) ? current[sectionId] : {};
      return {
        ...current,
        [sectionId]: { ...previous, [fieldId]: { action, ...(value === undefined ? {} : { value }) } },
      };
    });
  };
  return (
    <div className="space-y-3">
      {sections.map((section) => (
        <section
          key={section.id}
          className={`rounded-xl border border-border border-l-4 bg-card p-4 ${accents[section.style ?? 'default']}`}
        >
          <h3 className="text-sm font-semibold">
            {section.icon && (
              <span aria-hidden className="mr-2">
                {section.icon}
              </span>
            )}
            {section.title}
          </h3>
          {section.description && (
            <p className="mt-1 whitespace-pre-wrap text-xs leading-5 text-muted-foreground">{section.description}</p>
          )}
          <div className="mt-3 divide-y divide-border">
            {section.fields.map((field) => {
              const values = Object.prototype.hasOwnProperty.call(selection, section.id) ? selection[section.id] : {};
              const selected = Object.prototype.hasOwnProperty.call(values, field.id) ? values[field.id] : undefined;
              return (
                <div key={field.id} className="space-y-2 py-3 first:pt-0 last:pb-0">
                  <h4 className="text-xs font-medium">{field.label}</h4>
                  {field.expected !== undefined && (
                    <p className="whitespace-pre-wrap break-words rounded-md bg-primary/5 p-2 text-xs leading-5">
                      <span className="mr-2 text-muted-foreground">{field.expectedLabel || '预期'}</span>
                      {field.expected}
                    </p>
                  )}
                  {field.actual !== undefined && (
                    <p className="whitespace-pre-wrap break-words rounded-md bg-muted p-2 text-xs leading-5">
                      <span className="mr-2 text-muted-foreground">{field.actualLabel || '实际'}</span>
                      {field.actual}
                    </p>
                  )}
                  {canAct && ((field.actions?.length ?? 0) > 0 || field.customizable) && (
                    <div className="space-y-2">
                      <div
                        role="group"
                        aria-label={`${section.title}：${field.label}处理意见`}
                        className="flex flex-wrap gap-2"
                      >
                        {field.actions?.map((action) => (
                          <Button
                            key={action.key}
                            size="sm"
                            variant={
                              selected?.action === action.key
                                ? action.type === 'danger'
                                  ? 'destructive'
                                  : 'default'
                                : 'outline'
                            }
                            disabled={disabled}
                            aria-pressed={selected?.action === action.key}
                            onClick={() => choose(section.id, field.id, action.key)}
                          >
                            {action.label}
                          </Button>
                        ))}
                        {field.customizable && !field.actions?.some((action) => action.key === 'customize') && (
                          <Button
                            size="sm"
                            variant={selected?.action === 'customize' ? 'default' : 'outline'}
                            disabled={disabled}
                            aria-pressed={selected?.action === 'customize'}
                            onClick={() => choose(section.id, field.id, 'customize')}
                          >
                            自定义
                          </Button>
                        )}
                      </div>
                      {selected?.action === 'customize' && (
                        <Textarea
                          aria-label={`${section.title}：${field.label}自定义内容`}
                          value={selected.value ?? ''}
                          disabled={disabled}
                          placeholder={field.placeholder || '填写自定义内容'}
                          onChange={(event) => choose(section.id, field.id, 'customize', event.target.value)}
                          rows={3}
                        />
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
