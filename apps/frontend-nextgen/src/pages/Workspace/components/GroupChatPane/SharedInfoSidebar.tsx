import { WORKSPACE_RIGHT_PANEL_LAYOUT } from '@/components/Workspace/workspacePanelLayout';
import type { GroupContextView } from '@/services/workspace/groupContextService';
import { ManagePanelHeader } from '../ManagePanel/ManagePanelHeader';
import { SharedInfoList } from '../ManagePanel/SharedInfoList';
import { ResizableWorkspaceSidebar } from '../ResizableWorkspaceSidebar';

interface SharedInfoSidebarProps {
  open: boolean;
  view: GroupContextView;
  viewerId?: string | null;
  names: ReadonlyMap<string, string>;
  onClose: () => void;
}

export function SharedInfoSidebar({ open, view, viewerId, names, onClose }: SharedInfoSidebarProps) {
  return (
    <ResizableWorkspaceSidebar
      ariaLabel="群上下文"
      side="right"
      open={open}
      onDismiss={open ? onClose : undefined}
      {...WORKSPACE_RIGHT_PANEL_LAYOUT}
      className="bg-background"
    >
      {open && (
        <div className="flex h-full flex-col">
          <ManagePanelHeader title="群上下文" subtitle="仅展示您有权查看的群上下文" closeLabel="关闭群上下文" onClose={onClose} />
          <div className="app-scrollbar flex-1 overflow-y-auto p-4">
            <SharedInfoList view={view} viewerId={viewerId} names={names} />
          </div>
        </div>
      )}
    </ResizableWorkspaceSidebar>
  );
}
