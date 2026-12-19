import { Input, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui';
import type { HumanWaitCard } from '@/domain/workflowWaitCards';
import { HUMAN_TEXT_MAX_LENGTH, type HumanInputValues } from '@/services/workspace/workflowHumanCardBridge';
import { useId, type ChangeEvent } from 'react';

export function HumanCardFields({
  fields,
  values,
  disabled,
  onChange,
}: {
  fields: HumanWaitCard['fields'];
  values: HumanInputValues;
  disabled: boolean;
  onChange: (name: string, value: string | number | boolean) => void;
}) {
  const prefix = useId();
  return (
    <div className="space-y-3">
      {fields.map((field, index) => {
        const id = `${prefix}-${index}`;
        const options = field.options ?? (field.type === 'boolean' ? [true, false] : undefined);
        const value = values[field.name];
        return (
          <div key={field.name} className="space-y-1.5">
            <label htmlFor={id} className="text-xs font-medium text-foreground">
              {field.label}
              {field.required ? (
                <span aria-hidden className="ml-1 text-destructive">
                  *
                </span>
              ) : null}
            </label>
            {options ? (
              <Select
                disabled={disabled}
                value={value === undefined ? '' : String(options.indexOf(value))}
                onValueChange={(key) => onChange(field.name, options[Number(key)])}
              >
                <SelectTrigger
                  id={id}
                  aria-required={field.required}
                  aria-describedby={field.description ? `${id}-description` : undefined}
                >
                  <SelectValue placeholder={field.placeholder || '请选择'} />
                </SelectTrigger>
                <SelectContent>
                  {options.map((option, optionIndex) => (
                    <SelectItem key={optionIndex} value={String(optionIndex)}>
                      {typeof option === 'boolean' ? (option ? '是' : '否') : String(option)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <Input
                id={id}
                type={field.type === 'number' ? 'number' : 'text'}
                step={field.type === 'number' ? 'any' : undefined}
                value={value === undefined ? '' : String(value)}
                disabled={disabled}
                placeholder={field.placeholder}
                aria-required={field.required}
                aria-describedby={field.description ? `${id}-description` : undefined}
                maxLength={HUMAN_TEXT_MAX_LENGTH}
                onChange={(event: ChangeEvent<HTMLInputElement>) => onChange(field.name, event.target.value)}
              />
            )}
            {field.description ? (
              <p id={`${id}-description`} className="text-xs text-muted-foreground">
                {field.description}
              </p>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
