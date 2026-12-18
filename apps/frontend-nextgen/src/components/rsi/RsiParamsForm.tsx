/** Dynamic form fields generated from a strategy's JSON Schema params_schema. */
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';

interface JsonSchemaProperty {
  type?: string | string[];
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  description?: string;
}

interface ParamsSchema {
  properties?: Record<string, JsonSchemaProperty>;
}

const inputCls = 'w-full rounded-md border border-input bg-background px-2 py-1 text-xs';
const DEFAULT_SELECTION = 'default';
const ENUM_VALUE_PREFIX = 'enum:';

function primaryType(prop: JsonSchemaProperty): string {
  if (Array.isArray(prop.type)) {
    return prop.type.find((t) => t !== 'null') ?? 'string';
  }
  return prop.type ?? 'string';
}

export function RsiParamsForm({
  schema,
  value,
  onChange,
  disabled,
}: {
  schema: unknown;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  disabled?: boolean;
}) {
  const props = (schema as ParamsSchema | null | undefined)?.properties;
  if (!props || Object.keys(props).length === 0) return null;

  const updateKey = (key: string, nextVal: unknown) => {
    const next = { ...value };
    if (nextVal === undefined || nextVal === '') {
      delete next[key];
    } else {
      next[key] = nextVal;
    }
    onChange(next);
  };

  return (
    <fieldset className="space-y-2 rounded-md border border-input bg-card p-3" disabled={disabled}>
      <legend className="px-1 text-xs font-medium text-muted-foreground">策略运行参数</legend>
      {Object.entries(props).map(([key, prop]) => {
        const kind = primaryType(prop);
        const current = value[key];

        if (kind === 'boolean') {
          return (
            <label key={key} className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={Boolean(current)}
                onChange={(e) => updateKey(key, e.target.checked)}
              />
              <span>{key}</span>
            </label>
          );
        }

        if (Array.isArray(prop.enum) && prop.enum.length > 0) {
          // Radix caches option text by identity; keep string values stable across schema reorders.
          const options = [...new Set(prop.enum.map(String))];
          const selected =
            typeof current === 'string' && current !== '' && options.includes(current)
              ? `${ENUM_VALUE_PREFIX}${current}`
              : DEFAULT_SELECTION;
          return (
            <div key={key} className="block space-y-1 text-xs">
              <span className="text-muted-foreground">{key}</span>
              {/* Reset the root on disable so an already-open portal closes immediately. */}
              <Select
                key={disabled ? 'disabled' : 'enabled'}
                value={selected}
                disabled={disabled}
                onValueChange={(selection) => {
                  if (disabled) return;
                  updateKey(
                    key,
                    selection === DEFAULT_SELECTION ? undefined : selection.slice(ENUM_VALUE_PREFIX.length),
                  );
                }}
              >
                <SelectTrigger aria-label={key}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={DEFAULT_SELECTION}>（默认）</SelectItem>
                  {options.map((option) => (
                    <SelectItem key={`${ENUM_VALUE_PREFIX}${option}`} value={`${ENUM_VALUE_PREFIX}${option}`}>
                      {option}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          );
        }

        if (kind === 'integer' || kind === 'number') {
          return (
            <label key={key} className="block space-y-1 text-xs">
              <span className="text-muted-foreground">{key}</span>
              <input
                type="number"
                className={inputCls}
                min={prop.minimum}
                max={prop.maximum}
                value={typeof current === 'number' ? current : ''}
                onChange={(e) =>
                  updateKey(key, e.target.value === '' ? undefined : Number(e.target.value))
                }
              />
            </label>
          );
        }

        if (kind === 'array') {
          const text = Array.isArray(current) ? current.map(String).join(', ') : '';
          return (
            <label key={key} className="block space-y-1 text-xs">
              <span className="text-muted-foreground">{key}（逗号分隔）</span>
              <input
                type="text"
                className={inputCls}
                value={text}
                placeholder="例如：item1, item2"
                onChange={(e) => {
                  const items = e.target.value
                    .split(',')
                    .map((s) => s.trim())
                    .filter(Boolean);
                  updateKey(key, items.length ? items : undefined);
                }}
              />
            </label>
          );
        }

        return (
          <label key={key} className="block space-y-1 text-xs">
            <span className="text-muted-foreground">{key}</span>
            <input
              type="text"
              className={inputCls}
              value={typeof current === 'string' ? current : ''}
              onChange={(e) => updateKey(key, e.target.value || undefined)}
            />
          </label>
        );
      })}
    </fieldset>
  );
}
