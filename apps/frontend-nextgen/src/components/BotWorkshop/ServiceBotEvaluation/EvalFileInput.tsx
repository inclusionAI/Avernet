import { Button } from '@/components/ui/Button';
import { formatFileSize } from '@/pages/BotWorkshop/Evaluation/evalFilesValidation';
import type { ChangeEvent } from 'react';
import { useId, useRef } from 'react';
import { X } from 'lucide-react';

interface EvalFileInputProps {
  label: string;
  accept?: string;
  supportedFileTypes?: string;
  hint?: string;
  error?: string;
  disabled?: boolean;
  file?: File;
  files?: File[];
  maxFiles?: number;
  multiple?: boolean;
  onFileRemove?: (file: File) => void;
  onSelect?: (file?: File) => void;
  onFilesSelect?: (files?: File[]) => void;
}

export function EvalFileInput({
  label,
  accept,
  supportedFileTypes,
  hint,
  error,
  disabled,
  file,
  files,
  maxFiles,
  multiple,
  onFileRemove,
  onSelect,
  onFilesSelect,
}: EvalFileInputProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = `eval-file-${useId()}`;
  const errorId = `eval-file-error-${useId()}`;
  const selectedFiles = multiple ? files ?? [] : file ? [file] : [];
  const totalBytes = selectedFiles.reduce((sum, item) => sum + item.size, 0);
  const countText = maxFiles
    ? `${selectedFiles.length}/${maxFiles}`
    : `${selectedFiles.length}`;
  const selectedText = selectedFiles.length
    ? `已选择 ${countText} 个文件，合计 ${formatFileSize(totalBytes)}`
    : '未选择文件';

  return (
    <div
      className={`rounded-lg border border-dashed border-border bg-muted/30 p-4 ${
        disabled ? 'opacity-80' : ''
      }`}
    >
      <label
        htmlFor={inputId}
        aria-disabled={disabled || undefined}
        className={`flex min-h-28 flex-col justify-center rounded-lg text-center transition ${
          disabled ? 'cursor-not-allowed' : 'cursor-pointer hover:bg-primary/5'
        }`}
      >
        <span className="text-sm font-medium text-foreground">{label}</span>
        {hint ? (
          <span className="mt-1 text-xs text-muted-foreground">{hint}</span>
        ) : null}
        {supportedFileTypes ? (
          <span className="mt-1 flex items-center justify-center break-words text-xs leading-5 text-muted-foreground">
            支持文件类型：{supportedFileTypes}
          </span>
        ) : null}
        <span className="mt-1 truncate text-xs text-muted-foreground">{selectedText}</span>
      </label>
      <input
        ref={inputRef}
        id={inputId}
        type="file"
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        className="sr-only"
        aria-label={label}
        aria-invalid={Boolean(error) || undefined}
        aria-describedby={error ? errorId : undefined}
        onChange={(event: ChangeEvent<HTMLInputElement>) => {
          if (disabled) return;
          const selectedFiles = Array.from(event.target.files ?? []);
          event.target.value = '';
          if (multiple) {
            onFilesSelect?.(selectedFiles);
            return;
          }
          onSelect?.(selectedFiles[0]);
        }}
      />
      {selectedFiles.length ? (
        <ul
          role="list"
          aria-label={`${label}文件列表`}
          className="mt-3 space-y-1 rounded-lg bg-background px-3 py-2"
        >
          {selectedFiles.map((item, index) => (
            <li key={`${item.name}-${index}`} className="flex items-center gap-2 text-xs text-foreground">
              <span className="w-4 shrink-0 text-muted-foreground">{index + 1}</span>
              <span className="min-w-0 flex-1 truncate">{item.name}</span>
              <span className="shrink-0 text-muted-foreground">{formatFileSize(item.size)}</span>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`移除文件：${item.name}`}
                disabled={disabled}
                onClick={() => {
                  if (disabled) return;
                  onFileRemove?.(item);
                }}
                className="size-6 rounded-md p-0 text-muted-foreground hover:text-destructive"
              >
                <X aria-hidden className="size-3.5" />
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {error ? (
        <p id={errorId} className="mt-2 text-left text-xs leading-5 text-destructive" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
