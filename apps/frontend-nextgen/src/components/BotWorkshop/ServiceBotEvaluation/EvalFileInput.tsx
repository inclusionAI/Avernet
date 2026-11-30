import type { ChangeEvent } from 'react';
import { useRef } from 'react';

interface EvalFileInputProps {
  label: string;
  accept?: string;
  supportedFileTypes?: string;
  hint?: string;
  file?: File;
  files?: File[];
  multiple?: boolean;
  onSelect?: (file?: File) => void;
  onFilesSelect?: (files?: File[]) => void;
}

export function EvalFileInput({
  label,
  accept,
  supportedFileTypes,
  hint,
  file,
  files,
  multiple,
  onSelect,
  onFilesSelect,
}: EvalFileInputProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const selectedText = multiple
    ? files?.length
      ? `已选择 ${files.length} 个文件`
      : '未选择文件'
    : file?.name ?? '未选择文件';

  return (
    <label
      className="flex min-h-28 cursor-pointer flex-col justify-center rounded-lg border border-dashed border-border bg-muted/30 px-4 text-center transition hover:border-primary/50 hover:bg-primary/5"
      title={multiple ? files?.map((file) => file.name).join('\n') : file?.name}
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
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        multiple={multiple}
        className="sr-only"
        onChange={(event: ChangeEvent<HTMLInputElement>) => {
          const selectedFiles = Array.from(event.target.files ?? []);
          if (multiple) {
            onFilesSelect?.(selectedFiles);
            return;
          }
          onSelect?.(selectedFiles[0]);
        }}
      />
    </label>
  );
}
