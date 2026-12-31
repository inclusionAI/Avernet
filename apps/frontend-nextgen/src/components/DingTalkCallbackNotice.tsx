import { Button } from '@/components/ui/Button';
import { Copy } from 'lucide-react';
import { useRef } from 'react';
import { toast } from 'sonner';

export function DingTalkCallbackNotice({ url }: { url?: string }) {
  const address = useRef<HTMLElement>(null);
  if (!url) return null;

  const copy = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url);
      } else {
        // HTTP 部署可能没有 Clipboard API，复制失败时保留选区供手动复制。
        const selection = window.getSelection();
        if (!selection || !address.current) throw new Error();
        selection.selectAllChildren(address.current);
        if (!document.execCommand('copy')) throw new Error();
        selection.removeAllRanges();
      }
      toast.success('回调地址已复制');
    } catch {
      toast.error('复制失败，请手动复制回调地址');
    }
  };

  return (
    <div className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-3">
      <p className="m-0 text-sm font-medium">蚂蚁钉回调配置</p>
      <p className="m-0 text-xs text-muted-foreground">请在蚂蚁钉开放平台将该机器人的回调地址设置为以下地址。</p>
      <div className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-background px-3 py-2">
        <code ref={address} className="min-w-0 flex-1 select-all break-all text-xs">
          {url}
        </code>
        <Button variant="ghost" size="icon" aria-label="复制回调地址" onClick={() => void copy()}>
          <Copy className="size-4" />
        </Button>
      </div>
    </div>
  );
}
