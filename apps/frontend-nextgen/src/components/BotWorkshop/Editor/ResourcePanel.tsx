import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { BotEditorResource, BotEditorResourcePreview } from '@/domain/botEditor';
import { buildVisibleResourceTree } from '@/services/botWorkshop/resourceTree';
import { FolderPlus, Search, Upload, X } from 'lucide-react';
import { toast } from 'sonner';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ResourcePanelRow } from './ResourcePanelRow';
import { ResourcePreviewDrawer } from './ResourcePreviewDrawer';

const emptyResourceSearch = async () => ({ items: [] as BotEditorResource[], truncated: false });

export function ResourcePanel({
  resources,
  editable,
  desktop = false,
  onOpenFolder,
  onCreateDirectory,
  onDelete,
  onUpload,
  onPreview,
  onDownload,
  onCopyPath,
  onLoadDirectory,
  onSearch = emptyResourceSearch,
  loadingPaths,
  errors = {},
  loadedPaths,
  onRetry,
  rootReady = true,
}: {
  resources: BotEditorResource[];
  editable: boolean;
  desktop?: boolean;
  onOpenFolder?: (path?: string) => Promise<void>;
  onCreateDirectory: (path: string) => Promise<void>;
  onDelete: (path: string) => Promise<void>;
  onUpload: (path: string, file: File) => Promise<void>;
  onPreview: (path: string) => Promise<BotEditorResourcePreview>;
  onDownload: (path: string, type: BotEditorResource['type']) => Promise<void>;
  onCopyPath: (path: string) => Promise<void>;
  onLoadDirectory: (path: string) => Promise<void>;
  onSearch?: (keyword: string) => Promise<{ items: BotEditorResource[]; truncated: boolean }>;
  loadingPaths: string[];
  errors?: Record<string, string>;
  loadedPaths?: string[];
  onRetry?: (path: string) => Promise<void>;
  rootReady?: boolean;
}) {
  const [path, setPath] = useState('');
  const [preview, setPreview] = useState<{ path: string; result: BotEditorResourcePreview }>();
  const [directory, setDirectory] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [createParent, setCreateParent] = useState('');
  const [creating, setCreating] = useState(false);
  const [expanded, setExpanded] = useState<string[]>([]);
  const [searchKeyword, setSearchKeyword] = useState('');
  const [searchResult, setSearchResult] = useState<{ items: BotEditorResource[]; truncated: boolean }>();
  const [searching, setSearching] = useState(false);
  const searchSequence = useRef(0);
  const [localLoadedPaths, setLocalLoadedPaths] = useState<string[]>([]);
  const effectiveLoadedPaths = loadedPaths ?? localLoadedPaths;
  const uploadRef = useRef<HTMLInputElement>(null);
  const uploadDirectoryRef = useRef('');
  const uploadTargetInvalid = useRef(false);
  useEffect(() => {
    if (loadedPaths) setExpanded((current) => {
      const retained = current.filter((path) => loadedPaths.includes(path) || loadingPaths.includes(path) || Boolean(errors[path]));
      return retained.length === current.length ? current : retained;
    });
  }, [loadedPaths, loadingPaths, errors]);
  useEffect(() => {
    if (!rootReady || loadingPaths.includes('') || errors['']) return;
    // A missing descendant is only conclusive when its direct parent was loaded.
    const confirmedMissing = (candidate: string) => {
      let parent = '';
      for (const part of candidate.split('/').filter(Boolean)) {
        if (!(loadedPaths ?? ['']).includes(parent) || loadingPaths.includes(parent) || errors[parent]) return false;
        const currentParent = parent;
        const child = currentParent ? `${currentParent}/${part}` : part;
        if (!resources.some((item) => item.parentPath === currentParent && item.path === child && item.type === 'folder')) return true;
        parent = child;
      }
      return false;
    };
    if (directory && confirmedMissing(directory)) setDirectory('');
    if (uploadDirectoryRef.current && confirmedMissing(uploadDirectoryRef.current)) uploadTargetInvalid.current = true;
    if (createOpen && createParent && confirmedMissing(createParent)) {
      setCreateOpen(false);
      setCreateParent('');
    }
  }, [resources, rootReady, loadingPaths, loadedPaths, errors, directory, createOpen, createParent]);
  const visibleResources = useMemo(() => buildVisibleResourceTree(resources, expanded), [expanded, resources]);
  useEffect(() => {
    const keyword = searchKeyword.trim();
    const sequence = ++searchSequence.current;
    if (!keyword || desktop) {
      setSearchResult(undefined);
      setSearching(false);
      return;
    }
    setSearching(true);
    const timer = window.setTimeout(() => {
      void onSearch(keyword).then(
        (result) => {
          if (searchSequence.current === sequence) setSearchResult(result);
        },
        () => {
          if (searchSequence.current === sequence) setSearchResult({ items: [], truncated: false });
        },
      ).finally(() => {
        if (searchSequence.current === sequence) setSearching(false);
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [desktop, onSearch, searchKeyword]);
  const uploadToDirectory = async (target: string, file: File) => {
    await onUpload(target ? `${target}/${file.name}` : file.name, file);
    if (target) await onLoadDirectory(target);
  };
  const toggleDirectory = (target: string) => {
    const open = expanded.includes(target);
    setDirectory(target);
    if (open) {
      setExpanded((current) => current.filter((path) => path !== target));
      return;
    }
    setExpanded((current) => [...current, target]);
    if (!effectiveLoadedPaths.includes(target)) {
      void onLoadDirectory(target).then(() => {
        if (!loadedPaths) setLocalLoadedPaths((current) => [...new Set([...current, target])]);
      }).catch(() => undefined);
    }
  };
  return (
    <div className="flex min-h-full flex-col bg-background">
      <div className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-divider bg-card px-8 lg:px-10">
        <div className="min-w-0">
          <h2 className="m-0 truncate text-sm font-semibold">资源目录</h2>
          <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">上传文件、新建目录，支持预览、下载与删除。</p>
        </div>
        <div className="flex max-w-full shrink-0 justify-end gap-2">
          {desktop && onOpenFolder ? (
            <Button variant="outline" size="md" onClick={() => void onOpenFolder(directory || undefined)}>
              打开本地目录
            </Button>
          ) : null}
          <Input
            ref={uploadRef}
            hidden
            type="file"
            aria-label="资源文件选择"
            onChange={(event) => {
              const file = event.target.files?.[0];
              const target = uploadDirectoryRef.current;
              // 失败提示已由 act 的 toast 负责，吞掉传播避免 dev 遮罩报 Unhandled Rejection
              if (file && uploadTargetInvalid.current) toast.error('目标目录已不存在，请重新选择');
              else if (file) void uploadToDirectory(target, file).catch(() => undefined);
              event.target.value = '';
            }}
          />
          <Button
            variant="outline"
            size="md"
            disabled={!editable}
            leftIcon={<Upload className="size-4" />}
            onClick={() => {
              uploadDirectoryRef.current = directory;
              uploadTargetInvalid.current = false;
              uploadRef.current?.click();
            }}
          >
            上传文件
          </Button>
          <Button
            variant="outline"
            size="md"
            disabled={!editable}
            leftIcon={<FolderPlus className="size-4" />}
            onClick={() => {
              setCreateParent(directory);
              setCreateOpen(true);
            }}
          >
            新建目录
          </Button>
        </div>
      </div>
      <div className="border-b border-divider bg-card px-8 py-3 lg:px-10">
        <div className="relative max-w-md" title={desktop ? '桌面 Bot 暂不支持搜索文件' : undefined}>
          <Search aria-hidden className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            aria-label="按文件名搜索文件"
            value={searchKeyword}
            disabled={desktop}
            onChange={(event) => setSearchKeyword(event.target.value)}
            placeholder={desktop ? '桌面 Bot 暂不支持搜索文件' : '按文件名搜索文件...'}
            className="pl-9 pr-9"
          />
          {searchKeyword ? (
            <button
              type="button"
              aria-label="清空文件搜索"
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground hover:bg-muted"
              onClick={() => setSearchKeyword('')}
            >
              <X aria-hidden className="size-4" />
            </button>
          ) : null}
        </div>
      </div>
      <div className="w-full px-4 pb-6 pt-3">
        {searchKeyword.trim() ? (
          searching ? (
            <div role="status" className="text-sm text-muted-foreground">正在搜索文件…</div>
          ) : searchResult?.items.length ? (
            <div>
              {searchResult.items.map((item) => (
                <ResourcePanelRow
                  key={item.path}
                  item={item}
                  depth={0}
                  isOpen={false}
                  dirLoading={false}
                  selected={preview?.path === item.path}
                  editable={editable}
                  desktop={desktop}
                  onToggleDirectory={() => undefined}
                  onPreviewFile={(target) => void onPreview(target).then((result) => setPreview({ path: target, result })).catch(() => undefined)}
                  onCopyPath={onCopyPath}
                  onDownload={onDownload}
                  onDelete={onDelete}
                />
              ))}
              {searchResult.truncated ? <p className="px-2 pt-2 text-xs text-muted-foreground">结果较多，仅展示前 500 项。</p> : null}
            </div>
          ) : searchResult ? (
            <div className="rounded-xl border border-dashed border-border bg-card py-14">
              <Empty compact title="未找到匹配文件" description="请尝试其他文件名关键词。" />
            </div>
          ) : null
        ) : (
          <>
        {(loadingPaths.includes('') || (!rootReady && !errors[''])) && (
          <div role="status" className="mb-3 text-sm text-muted-foreground">正在加载资源…</div>
        )}
        {Object.entries(errors).map(([failedPath, message]) => (
          <div key={failedPath} role="alert" className="mb-3 flex items-center justify-between gap-3 rounded-md border border-border p-3">
            <span>{failedPath ? `${failedPath}：` : ''}{message}</span>
            <Button variant="outline" size="sm" disabled={loadingPaths.includes(failedPath)} onClick={() => void onRetry?.(failedPath).catch(() => undefined)}>重试</Button>
          </div>
        ))}
        {resources.length ? (
          <div>
            {visibleResources.map(({ item, depth }) => (
              <ResourcePanelRow
                key={item.path}
                item={item}
                depth={depth}
                isOpen={expanded.includes(item.path)}
                dirLoading={loadingPaths.includes(item.path)}
                selected={directory === item.path || preview?.path === item.path}
                editable={editable}
                desktop={desktop}
                onToggleDirectory={toggleDirectory}
                onAddFileTo={(target) => {
                  uploadDirectoryRef.current = target;
                  uploadTargetInvalid.current = false;
                  uploadRef.current?.click();
                }}
                onCreateSubdirectory={(parent) => {
                  setCreateParent(parent);
                  setCreateOpen(true);
                }}
                onPreviewFile={(target) =>
                  void onPreview(target)
                    .then((result) => setPreview({ path: target, result }))
                    .catch(() => undefined)
                }
                onCopyPath={onCopyPath}
                onDownload={onDownload}
                onDelete={onDelete}
              />
            ))}
          </div>
        ) : rootReady && !errors[''] && !loadingPaths.includes('') ? (
          <div className="rounded-xl border border-dashed border-border bg-card py-14">
            <Empty compact title="工作区为空" description="当前目录没有文件或文件夹。" />
          </div>
        ) : null}
          </>
        )}
      </div>
      <ResourcePreviewDrawer preview={preview} onClose={() => setPreview(undefined)} />
      <Modal open={createOpen} onOpenChange={setCreateOpen}>
        <ModalContent>
          <ModalHeader>
            <ModalTitle>{createParent ? `在 ${createParent} 中新建子目录` : '新建目录'}</ModalTitle>
          </ModalHeader>
          <Input
            autoFocus
            value={path}
            onChange={(event) => setPath(event.target.value)}
            placeholder="输入目录名称"
            disabled={creating}
          />
          <ModalFooter>
            <Button variant="secondary" disabled={creating} onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button
              disabled={!path.trim()}
              loading={creating}
              onClick={() =>
                void (async () => {
                  setCreating(true);
                  try {
                    await onCreateDirectory(createParent ? `${createParent}/${path.trim()}` : path.trim());
                    if (createParent) await onLoadDirectory(createParent);
                    setPath('');
                    setCreateOpen(false);
                  } catch {
                    // 失败提示已由 act 的 toast 负责，吞掉传播避免 dev 遮罩报 Unhandled Rejection
                  } finally {
                    setCreating(false);
                  }
                })()
              }
            >
              创建
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </div>
  );
}
