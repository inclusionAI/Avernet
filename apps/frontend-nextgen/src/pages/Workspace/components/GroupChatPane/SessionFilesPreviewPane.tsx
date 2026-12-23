import { SafeHtml } from '@/components/Common/RichContent';
import { Badge, Button, IconButton } from '@/components/ui';
import type { SessionFilePreviewState } from '@/pages/Workspace/hooks/useSessionFilePreview';
import { formatFileSize } from '@/services/workspace/sessionFileUtils';
import { ArrowLeft, Download, FileText, FolderOpen, Reply, Share2 } from 'lucide-react';
import { isMarkdownFile, renderSessionFileMarkdown } from './sessionFileMarkdown';
/** 预览面板所需的最小文件字段（群聊 / 单聊共用）。 */
export interface PreviewFile {
  name: string;
  size: number;
}

const KIND_META: Record<
  Exclude<SessionFilePreviewState['kind'], 'other'>,
  { label: string; tone: 'primary' | 'warning' }
> = {
  text: { label: '文本', tone: 'primary' },
  pdf: { label: 'PDF', tone: 'warning' },
  image: { label: '图片', tone: 'primary' },
  video: { label: '视频', tone: 'primary' },
  html: { label: '网页', tone: 'primary' },
  pptx: { label: 'PPT', tone: 'primary' },
};

interface UnsupportedPreviewProps {
  onDownload: () => void;
}

function UnsupportedPreview({ onDownload }: UnsupportedPreviewProps) {
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center justify-center py-10 text-center text-muted-foreground">
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-muted text-muted-foreground">
        <FileText className="h-6 w-6" aria-hidden />
      </div>
      <p className="m-0 text-sm font-semibold text-foreground">该文件类型暂不支持预览</p>
      <p className="mt-2 text-sm leading-6">请下载后使用对应软件查看</p>
      <Button
        size="md"
        variant="secondary"
        className="mt-5 bg-muted/40 text-foreground hover:bg-muted"
        leftIcon={<Download className="h-3.5 w-3.5" aria-hidden />}
        onClick={onDownload}
      >
        下载文件
      </Button>
    </div>
  );
}

interface PreviewBodyProps {
  file: PreviewFile;
  preview: SessionFilePreviewState;
  onDownload: () => void;
}

function PreviewBody({ file, preview, onDownload }: PreviewBodyProps) {
  if (preview.kind === 'other' || preview.status === 'unsupported') {
    return <UnsupportedPreview onDownload={onDownload} />;
  }
  if (preview.status === 'loading') {
    return (
      <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-3 py-10 text-muted-foreground">
        <div className="h-6 w-6 animate-spin rounded-full border-2 border-primary border-t-transparent" />
        <span className="text-sm">正在加载预览…</span>
      </div>
    );
  }
  if (preview.status === 'error') {
    return (
      <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 py-10 text-muted-foreground">
        <p className="m-0 text-sm font-semibold text-destructive">预览加载失败</p>
        <p className="m-0 text-xs">{preview.errorMessage ?? '请稍后重试或下载文件查看。'}</p>
      </div>
    );
  }

  if (preview.kind === 'image' && preview.contentUrl) {
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-4">
        <img
          src={preview.contentUrl}
          alt={file.name}
          className="max-h-full max-w-full rounded-xl border border-border object-contain"
        />
      </div>
    );
  }

  if (preview.kind === 'video' && preview.contentUrl) {
    /* 视频内嵌播放器：原生 video 标签带播放控制，居中自适应（清单 §一）。 */
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-4">
        <video src={preview.contentUrl} controls className="max-h-full max-w-full rounded-xl" />
      </div>
    );
  }

  if (preview.kind === 'text' && preview.text !== null) {
    /* 已提供文本内容时沿用单聊自绘：md 走富文本渲染，json 美化缩进，其余等宽原文；
       群文件未提供文本内容，走下方 iframe 导航以避开跨域字节读取。
       滚动契约：分支根 flex-1（非 h-full 百分比——overflow 父级下解析不可靠），
       最内层 overflow-y-auto 独占滚动。 */
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {isMarkdownFile(file.name) ? (
          <SafeHtml
            className="markdown-body app-scrollbar min-h-0 flex-1 overflow-y-auto px-6 py-4 text-sm leading-6 text-foreground"
            html={renderSessionFileMarkdown(preview.text)}
          />
        ) : (
          <pre
            data-testid="session-files-plain-text"
            className="app-scrollbar m-0 min-h-0 flex-1 overflow-y-auto whitespace-pre-wrap break-all px-6 py-4 font-mono text-xs leading-6 text-foreground"
          >
            {preview.text}
          </pre>
        )}
        {preview.truncated ? (
          <div className="shrink-0 border-t border-divider px-6 py-3 text-xs text-muted-foreground">
            内容较长，仅显示部分，请下载查看完整内容。
          </div>
        ) : null}
      </div>
    );
  }

  if ((preview.kind === 'html' || (preview.kind === 'text' && preview.text === null)) && preview.contentUrl) {
    /* 群文本以 src 导航跟随存储重定向，不 fetch 字节或读取跨域 frame DOM。
       保留上方单聊自绘文本分支；sandbox 空值禁脚本/同源权限/弹窗/下载。 */
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <iframe title={file.name} src={preview.contentUrl} sandbox="" className="min-h-0 w-full flex-1 bg-background" />
      </div>
    );
  }

  if (preview.kind === 'pdf' && preview.contentUrl) {
    return (
      /* 平直铺满：去掉圆角与边框（副屏内部为平直分区风格），iframe 拿到全部可用高度。 */
      <div className="flex min-h-0 flex-1 flex-col">
        <iframe title={file.name} src={preview.contentUrl} className="min-h-0 w-full flex-1 bg-background" />
      </div>
    );
  }

  if (preview.kind === 'pptx' && preview.pptxHtml !== null) {
    /* Office(.pptx)：hook 侧客户端解析出的 HTML 文档串喂 srcDoc;sandbox 空值禁脚本/
       同源权限/弹窗/下载(文档内图片均为 data URL,无外部请求),对齐老版 iframe 口径。 */
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <iframe
          title={file.name}
          srcDoc={preview.pptxHtml}
          sandbox=""
          className="min-h-0 w-full flex-1 bg-background"
        />
      </div>
    );
  }

  return <UnsupportedPreview onDownload={onDownload} />;
}

interface PreviewPaneProps {
  file: PreviewFile | null;
  filesStateEmpty: boolean;
  preview: SessionFilePreviewState;
  onDownload: () => void;
  /** 引用到输入框（单聊副屏特有）：传入即在预览头渲染「引用」，群聊侧不传不受影响。 */
  onReference?: () => void;
  onShare?: () => void;
  /** 下钻模式：传入即在预览头渲染「返回文件列表」导航（合并原独立导航层，释放纵向空间）。 */
  onBack?: () => void;
}

export function PreviewPane({
  file,
  filesStateEmpty,
  preview,
  onDownload,
  onReference,
  onShare,
  onBack,
}: PreviewPaneProps) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-card">
      {file ? (
        <>
          {/* 两行预览头：工具行（返回 + 文件操作）与 meta 行（文件名 + 类型 badge + 大小）分离，
              最小副屏宽度下 badge 不再与长文件名/操作按钮挤同一行。 */}
          <header className="flex flex-col gap-1.5 border-b border-divider px-4 py-2.5">
            <div className="flex items-center gap-2">
              {onBack ? (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="返回文件列表"
                  leftIcon={<ArrowLeft className="h-3.5 w-3.5" aria-hidden />}
                  onClick={onBack}
                  className="px-2 text-muted-foreground hover:text-foreground"
                >
                  返回文件列表
                </Button>
              ) : null}
              <div className="ml-auto flex shrink-0 items-center gap-2">
                {/* 行操作同款 IconButton（2026-12-04 验收）：原 secondary 文字按钮与外侧
                    资源列表的悬停行操作视觉不一致，统一为 ghost 小图标 + Tooltip。 */}
                {onReference ? (
                  <IconButton
                    label="引用"
                    icon={<Reply className="h-3.5 w-3.5" aria-hidden />}
                    size="sm"
                    onClick={() => void onReference()}
                    className="h-5 w-5 text-muted-foreground hover:text-foreground"
                  />
                ) : null}
                {onShare ? (
                  <IconButton
                    label="分享"
                    icon={<Share2 className="h-3.5 w-3.5" aria-hidden />}
                    size="sm"
                    onClick={() => void onShare()}
                    className="h-5 w-5 text-muted-foreground hover:text-foreground"
                  />
                ) : null}
                <IconButton
                  label="下载"
                  icon={<Download className="h-3.5 w-3.5" aria-hidden />}
                  size="sm"
                  onClick={onDownload}
                  className="h-5 w-5 text-muted-foreground hover:text-foreground"
                />
              </div>
            </div>
            <div className="flex min-w-0 items-center gap-2">
              <h3 className="m-0 truncate text-sm font-semibold text-foreground">{file.name}</h3>
              {preview.kind !== 'other' && (
                /* shrink-0 + nowrap（2026-12-04 验收修复）：badge 缺省可压缩，默认副屏宽度下
                   「文本」等两字标签会被挤成逐字换行撑高，破坏 meta 行单行展示——锁自然宽度，
                   溢出收敛由文件名 truncate 承担（与右侧大小文本 shrink-0 同口径）。 */
                <Badge tone={KIND_META[preview.kind].tone} className="shrink-0 whitespace-nowrap">
                  {KIND_META[preview.kind].label}
                </Badge>
              )}
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{formatFileSize(file.size)}</span>
            </div>
          </header>

          {/* 滚动契约（验收修复）：外层不再 overflow-auto（h-full 百分比在其下解析不可靠），
              改为 flex 容器；各预览分支根 flex-1，滚动收敛到最内层 overflow-y-auto。 */}
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <PreviewBody file={file} preview={preview} onDownload={onDownload} />
          </div>
        </>
      ) : (
        <div className="flex min-h-0 flex-1 items-center justify-center px-4 text-center sm:px-8">
          <div className="flex max-w-sm flex-col items-center text-muted-foreground">
            <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-primary/10 text-primary">
              <FolderOpen className="h-6 w-6" aria-hidden />
            </div>
            <p className="m-0 text-sm font-semibold text-foreground">
              {filesStateEmpty ? '会话内暂时没有文件' : '选择一个文件开始预览'}
            </p>
            <p className="mt-2 text-sm leading-6">
              {filesStateEmpty
                ? '点击左侧「上传文件」即可上传资源，所有成员均可查看与管理。'
                : '文件预览会显示在这里。'}
            </p>
          </div>
        </div>
      )}
    </div>
  );
}

export default PreviewPane;
