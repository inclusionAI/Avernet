// src/components/SkillPackageDropzone/SkillPackageDropzone.tsx
//
// 统一的 Skill 包上传控件：同时服务于
// - Bot 工坊「添加 Skill → 我的 Skill」（density="compact"）
// - 能力管理「新建 Skill」（density="spacious"）
//
// 支持全浏览器 `input[webkitdirectory]` 目录选择、真实文件夹 / ZIP 拖拽上传，
// 以及可选的「上传 ZIP 压缩包」入口。所有样式使用语义设计 token。

import { Button } from '@/components/ui/Button';
import {
  getSkillRelativePath,
  isSkillZipFile,
  MAX_SKILL_UPLOAD_FILES,
  MAX_SKILL_UPLOAD_ZIP_BYTES,
  readDroppedSkillFiles,
} from '@/utils/skillPackageUpload';
import { FolderUp, Upload } from 'lucide-react';
import { useEffect, useRef, useState, type ChangeEvent, type DragEvent } from 'react';

export interface SkillPackageDropzoneProps {
  /** 空间密度：spacious 用于抽屉/全屏引导，compact 用于弹窗列表上方。 */
  density?: 'spacious' | 'compact';
  /** 目录上传或读入处理中。 */
  busy?: boolean;
  /** 外部禁用态（例如只读权限）。 */
  disabled?: boolean;
  /** ZIP 上传或解压处理中。 */
  zipBusy?: boolean;
  /** ZIP 处理中按钮文案。 */
  zipBusyLabel?: string;
  /** 就地错误提示文案。 */
  error?: string | null;
  /** 主区域辅助说明。 */
  hint?: string;
  /** ZIP 入口下方辅助说明（spacious 模式下渲染）。 */
  zipHint?: string;
  onSelectDirectoryFiles: (files: File[]) => void | Promise<void>;
  onSelectZipFile?: (archive: File) => void | Promise<void>;
  onError?: (message: string) => void;
}

const MAX_ZIP_MIB = MAX_SKILL_UPLOAD_ZIP_BYTES / 1024 / 1024;
const DEFAULT_SPACIOUS_HINT = '支持包含 SKILL.md 的本地文件夹，或单个 Skill 的 ZIP 压缩包';
const DEFAULT_SPACIOUS_ZIP_HINT = `仅支持单个 Skill 的 .zip 压缩包（≤${MAX_ZIP_MIB} MiB），自动解压并校验 SKILL.md`;
const DEFAULT_COMPACT_HINT = `支持包含 SKILL.md 的本地文件夹（≤${MAX_SKILL_UPLOAD_FILES} 个文件）或单个 .zip 压缩包（≤${MAX_ZIP_MIB} MiB），上传后勾选加入当前能力集。`;

export function SkillPackageDropzone({
  density = 'spacious',
  busy = false,
  disabled = false,
  zipBusy = false,
  zipBusyLabel = '上传中…',
  error = null,
  hint,
  zipHint,
  onSelectDirectoryFiles,
  onSelectZipFile,
  onError,
}: SkillPackageDropzoneProps) {
  const folderInputRef = useRef<HTMLInputElement>(null);
  const zipInputRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [readingDrop, setReadingDrop] = useState(false);
  const [localDropError, setLocalDropError] = useState<string | null>(null);
  const readingDropRef = useRef(false);
  const isDisabled = disabled || busy || zipBusy || readingDrop;
  const shownError = localDropError ?? error;

  // 外部错误变更或清空时同步清除本地拖拽错误，避免旧提示掩盖新状态。
  useEffect(() => {
    setLocalDropError(null);
  }, [error]);

  const reportError = (message: string) => {
    setLocalDropError(message);
    onError?.(message);
  };

  const clearLocalError = () => {
    if (localDropError) setLocalDropError(null);
  };

  const handleFolderChange = (event: ChangeEvent<HTMLInputElement>) => {
    const list = Array.from(event.target.files ?? []);
    event.target.value = ''; // 重置 value，允许再次选择同一目录触发 change
    if (list.length === 0) return;
    clearLocalError();
    void onSelectDirectoryFiles(list);
  };

  const handleZipChange = (event: ChangeEvent<HTMLInputElement>) => {
    const archive = event.target.files?.[0];
    event.target.value = ''; // 重置 value，允许再次选择同一压缩包
    if (!archive || !onSelectZipFile) return;
    clearLocalError();
    void onSelectZipFile(archive);
  };

  const handleDrop = async (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragOver(false);
    if (isDisabled || readingDropRef.current) return;
    readingDropRef.current = true;
    setReadingDrop(true);
    let dropped: File[];
    try {
      dropped = await readDroppedSkillFiles(event.dataTransfer);
    } catch {
      reportError('读取拖拽文件失败，请确认目录权限或改用按钮选择后重试。');
      return;
    } finally {
      readingDropRef.current = false;
      setReadingDrop(false);
    }
    if (dropped.length === 0) return;
    const isTopLevelZip = (file: File) =>
      isSkillZipFile(file) && !getSkillRelativePath(file).includes('/');
    const topLevelZipCount = dropped.filter(isTopLevelZip).length;
    // 仅将顶层拖入的单个 .zip 视为 ZIP 上传；目录内嵌套的 foo/bar.zip 保持按目录处理。
    if (topLevelZipCount > 0 && dropped.length > 1) {
      reportError('仅支持一次上传一个 .zip 压缩包，请重新选择。');
      return;
    }
    if (topLevelZipCount === 1) {
      if (!onSelectZipFile) {
        reportError('当前入口暂不支持 ZIP 压缩包，请选择本地文件夹。');
        return;
      }
      clearLocalError();
      await onSelectZipFile(dropped[0]);
      return;
    }
    clearLocalError();
    await onSelectDirectoryFiles(dropped);
  };

  const dragHandlers = {
    onDragOver: (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      if (!isDisabled) setDragOver(true);
    },
    onDragLeave: (event: DragEvent<HTMLDivElement>) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
        setDragOver(false);
      }
    },
    onDrop: (event: DragEvent<HTMLDivElement>) => void handleDrop(event),
  };

  const folderInput = (
    <input
      ref={folderInputRef}
      type="file"
      multiple
      className="hidden"
      aria-label="选择本地 Skill 目录"
      {...{ webkitdirectory: '' }}
      onChange={handleFolderChange}
    />
  );

  const zipInput = onSelectZipFile ? (
    <input
      ref={zipInputRef}
      type="file"
      accept=".zip,application/zip"
      className="hidden"
      aria-label="选择 Skill ZIP 压缩包"
      onChange={handleZipChange}
    />
  ) : null;

  const openFolderPicker = () => {
    if (!isDisabled) folderInputRef.current?.click();
  };

  const openZipPicker = () => {
    if (!isDisabled) zipInputRef.current?.click();
  };

  const dragClass = dragOver ? 'border-primary bg-primary/5' : 'border-border bg-card';
  const focusClass = isDisabled
    ? 'cursor-not-allowed opacity-60'
    : 'cursor-pointer focus-visible:border-primary focus-visible:bg-primary/5';

  if (density === 'compact') {
    return (
      <div className="flex flex-col gap-2">
        <div
          className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed p-3.5 transition-colors ${dragClass}`}
          {...dragHandlers}
        >
          {folderInput}
          {zipInput}
          <div
            role="button"
            tabIndex={isDisabled ? -1 : 0}
            aria-disabled={isDisabled}
            aria-label="点击或将 Skill 文件夹 / ZIP 压缩包拖拽到这里上传"
            className={`flex min-w-0 flex-1 items-center gap-3 rounded-lg outline-none ${focusClass}`}
            onClick={openFolderPicker}
            onKeyDown={(event) => {
              if (isDisabled) return;
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                openFolderPicker();
              }
            }}
          >
            <div className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground">
              <Upload className="size-5" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="m-0 text-sm font-medium text-foreground">点击或将文件拖拽到这里上传</p>
              <p className="m-0 mt-0.5 text-xs text-muted-foreground">{hint ?? DEFAULT_COMPACT_HINT}</p>
            </div>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              leftIcon={<FolderUp className="size-4" />}
              disabled={isDisabled}
              onClick={openFolderPicker}
            >
              {busy && !zipBusy ? '上传中…' : '上传本地目录'}
            </Button>
            {onSelectZipFile ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                leftIcon={<Upload className="size-4" />}
                disabled={isDisabled}
                onClick={openZipPicker}
              >
                {zipBusy ? zipBusyLabel : '上传 ZIP 压缩包'}
              </Button>
            ) : null}
          </div>
        </div>
        {shownError ? (
          <p role="alert" className="m-0 text-xs text-destructive">
            {shownError}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div
        role="button"
        tabIndex={isDisabled ? -1 : 0}
        aria-disabled={isDisabled}
        aria-label="点击或将 Skill 文件夹 / ZIP 压缩包拖拽到这里上传"
        className={`flex flex-col items-center rounded-2xl border border-dashed py-16 outline-none transition-colors ${focusClass} ${dragClass}`}
        onClick={openFolderPicker}
        onKeyDown={(event) => {
          if (isDisabled) return;
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            openFolderPicker();
          }
        }}
        {...dragHandlers}
      >
        {folderInput}
        <div className="mb-4 flex h-16 w-16 items-center justify-center rounded-xl bg-muted text-muted-foreground">
          <Upload className="size-8" />
        </div>
        <p className="m-0 text-sm text-foreground">点击或将文件拖拽到这里上传</p>
        <p className="m-0 mt-1 text-xs text-muted-foreground">{hint ?? DEFAULT_SPACIOUS_HINT}</p>
      </div>
      {onSelectZipFile ? (
        <div className="flex flex-col items-center gap-2">
          {zipInput}
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isDisabled}
            leftIcon={<Upload className="size-4" />}
            onClick={openZipPicker}
          >
            {zipBusy ? zipBusyLabel : '上传 ZIP 压缩包'}
          </Button>
          <p className="m-0 text-xs text-muted-foreground">{zipHint ?? DEFAULT_SPACIOUS_ZIP_HINT}</p>
        </div>
      ) : null}
      {shownError ? (
        <p role="alert" className="m-0 max-w-md self-center text-center text-xs text-destructive">
          {shownError}
        </p>
      ) : null}
    </div>
  );
}
