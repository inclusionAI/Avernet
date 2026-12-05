import { Input } from '@/components/ui/Input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import type { BotEditorModel, BotEditorRoutineInput } from '@/domain/botEditor';
import { Loader2 } from 'lucide-react';
import { RoutineModelSelect } from './RoutineModelSelect';

export function RoutineExecutionEnvironment({
  modelControl,
  form,
  models,
  loading,
  error,
  allowDefaultModel,
  showDivider = true,
  onChange,
}: {
  modelControl?: import('react').ReactNode;
  form: BotEditorRoutineInput;
  models: BotEditorModel[];
  loading: boolean;
  error: string;
  allowDefaultModel: boolean;
  /** 编辑器面板靠分割线隔离节；弹窗内用眉题分节，不需要再画一条线。 */
  showDivider?: boolean;
  onChange: (next: BotEditorRoutineInput) => void;
}) {
  return (
    <div className={showDivider ? 'border-t border-divider pt-4' : ''}>
      <p className="m-0 mb-3 text-sm font-medium text-foreground">执行环境</p>
      <div className="grid gap-4 sm:grid-cols-3">
        {modelControl ?? (
          <div className="block text-sm">
            模型
            <RoutineModelSelect
              models={models}
              model={form.model}
              runtime={form.runtime}
              loading={loading}
              allowDefaultModel={allowDefaultModel}
              onChange={(model, runtime) => onChange({ ...form, model, runtime })}
            />
            {loading ? (
              <span className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                <Loader2 className="size-3 animate-spin" />
                正在加载模型…
              </span>
            ) : error ? (
              <span className="mt-1 block text-xs text-destructive">{error}</span>
            ) : null}
          </div>
        )}
        <label className="block text-sm">
          时区
          <Select
            value={form.timezone || 'Asia/Shanghai'}
            onValueChange={(timezone) => onChange({ ...form, timezone })}
          >
            <SelectTrigger className="mt-1" aria-label="执行时区">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="Asia/Shanghai">Asia/Shanghai</SelectItem>
              <SelectItem value="UTC">UTC</SelectItem>
            </SelectContent>
          </Select>
        </label>
        <label className="block text-sm">
          超时时间（秒）
          <Input
            aria-label="超时时间（秒）"
            className="mt-1"
            type="number"
            min={1}
            value={form.timeoutSecs}
            onChange={(event) => onChange({ ...form, timeoutSecs: Number(event.target.value) })}
          />
        </label>
      </div>
    </div>
  );
}
