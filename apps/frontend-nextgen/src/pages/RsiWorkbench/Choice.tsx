import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import type { ReactNode } from 'react';

interface Props {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  children: ReactNode;
  compact?: boolean;
}

// The empty string is a real filter or version choice. Radix reserves it for clearing the trigger.
const encode = (value: string) => 'item:' + value;

export function ChoiceItem({ value, children }: { value: string; children: ReactNode }) {
  return <SelectItem value={encode(value)}>{children}</SelectItem>;
}

export function Choice({ label, value, onChange, disabled, children, compact }: Props) {
  return (
    <Select
      disabled={disabled}
      value={encode(value)}
      onValueChange={(next) => {
        if (next.startsWith('item:')) onChange(next.slice(5));
      }}
    >
      <SelectTrigger aria-label={label} className={compact ? 'w-auto shrink-0' : 'min-w-0'}>
        {compact ? '选择' : <SelectValue />}
      </SelectTrigger>
      <SelectContent>{children}</SelectContent>
    </Select>
  );
}

export function ReferenceField({
  label,
  value,
  onChange,
  disabled,
  options,
}: Omit<Props, 'children'> & { options: string[] }) {
  return (
    <div className="rs-reference">
      <label>
        {label}
        <input value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
      </label>
      {options.length > 0 && !disabled && (
        <Choice label={'选择' + label} compact value={value} onChange={onChange}>
          {options.map((option) => (
            <ChoiceItem key={option} value={option}>
              {option}
            </ChoiceItem>
          ))}
        </Choice>
      )}
    </div>
  );
}
