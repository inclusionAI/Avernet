import { UserSearchDropdown } from '@/components/Admin/SpaceMemberList/UserSearchDropdown';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Switch } from '@/components/ui/Switch';
import type { BotDomain } from '@/domain/botWorkshop';
import type { BotCollaborator, BotSpaceMember, BotSpaceOption } from '@/services/botWorkshop/botManagementService';
import { Loader2, Plus, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';

interface Props {
  mode?: 'space' | 'authorize' | 'request';
  bot?: BotDomain;
  spaces: BotSpaceOption[];
  loading: boolean;
  operation?: string;
  collaborators: BotCollaborator[];
  members: BotSpaceMember[];
  autoApproveEditorRequests?: boolean;
  policyError?: string;
  migrationError?: string;
  createdSpace?: BotSpaceOption;
  addedMigrationMemberIds?: string[];
  onClose: () => void;
  onChangeSpace: (id: number) => Promise<void>;
  onCreateTeamAndChangeSpace: (name: string, members: BotSpaceMember[]) => Promise<void>;
  onAddCollaborator: (userId: string, name: string | undefined, role: BotCollaborator['role']) => Promise<boolean>;
  onUpdateCollaborator: (id: number, role: BotCollaborator['role']) => Promise<void>;
  onRemoveCollaborator: (id: number) => Promise<void>;
  onEditorRequestPolicyChange: (autoApprove: boolean) => Promise<void>;
  onRequestAccess: (reason: string) => Promise<void>;
}

export function BotAccessModal(props: Props) {
  const {
    mode,
    bot,
    spaces,
    loading,
    operation,
    collaborators,
    members,
    autoApproveEditorRequests,
    policyError,
    onClose,
  } = props;
  const [spaceId, setSpaceId] = useState('');
  const [selectedUser, setSelectedUser] = useState<BotSpaceMember>();
  const [memberQuery, setMemberQuery] = useState('');
  const [memberOpen, setMemberOpen] = useState(false);
  const [spaceMode, setSpaceMode] = useState<'existing' | 'create'>('existing');
  const [teamName, setTeamName] = useState('');
  const [migrationMembers, setMigrationMembers] = useState<BotSpaceMember[]>([]);
  const [reason, setReason] = useState('');
  useEffect(() => {
    setSpaceId('');
    setSelectedUser(undefined);
    setMemberQuery('');
    setMemberOpen(false);
    setSpaceMode(mode === 'space' && bot?.needsSpaceMigration ? 'create' : 'existing');
    setTeamName(mode === 'space' && bot?.needsSpaceMigration ? `${bot.name}协作团队`.slice(0, 128) : '');
    setReason('');
    setMigrationMembers([]);
  }, [bot?.id, bot?.name, bot?.needsSpaceMigration, mode]);
  useEffect(() => {
    if (mode === 'space') {
      setMigrationMembers(collaborators.filter((member) => member.userId !== bot?.ownerId)
        .map(({ userId, name }) => ({ userId, name })));
    }
  }, [mode, bot?.id, bot?.ownerId, collaborators]);
  if (!mode || !bot) return null;
  const title = mode === 'space' ? '变更归属空间' : mode === 'authorize' ? '授权协作' : '申请操作权限';
  const availableMembers = members.filter(
    (member) => !collaborators.some((item) => item.userId === member.userId) && member.userId !== bot.ownerId,
  );
  const filteredMembers = availableMembers.filter((member) =>
    `${member.name} ${member.userId}`.toLowerCase().includes(memberQuery.trim().toLowerCase()),
  );
  return (
    <Modal open onOpenChange={(open) => !open && !(mode === 'space' && loading) && onClose()}>
      <ModalContent size="lg">
        <ModalHeader>
          <ModalTitle>{mode === 'space' ? title : `${title} · ${bot.name}`}</ModalTitle>
          {mode === 'space' ? <ModalDescription>{bot.name}</ModalDescription> : null}
        </ModalHeader>
        {mode === 'space' ? (
          <div className="space-y-6">
            <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-3 text-sm">
              <dt className="text-muted-foreground">当前归属</dt>
              <dd className="m-0">{bot.spaceName || (bot.spaceKind === 'personal' ? '个人空间' : '团队空间')}</dd>
              <dt className="text-muted-foreground">负责人</dt>
              <dd className="m-0">{bot.ownerName || bot.ownerId || '—'}</dd>
              <dt className="text-muted-foreground">{bot.needsSpaceMigration ? '协作成员（历史）' : '协作成员'}</dt>
              <dd className="m-0 break-words">
                {loading ? '加载中…' : props.migrationError ? '加载失败' : collaborators
                  .filter((member) => member.userId !== bot.ownerId)
                  .map((member) => `${member.name}（${member.role === 'admin' ? '共同管理员' : '编辑者'}）`)
                  .join('、') || '无'}
              </dd>
            </dl>
            <fieldset className="grid grid-cols-1 gap-4 border-t border-border pt-5 sm:grid-cols-2">
              <legend className="sr-only">变更方式</legend>
              <label className="flex items-center gap-2.5 text-sm">
                <input
                  type="radio"
                  name="bot-migration-mode"
                  className="accent-primary"
                  checked={spaceMode === 'create'}
                  disabled={loading}
                  onChange={() => setSpaceMode('create')}
                />
                创建新团队空间
              </label>
              <label className="flex items-center gap-2.5 text-sm">
                <input
                  type="radio"
                  name="bot-migration-mode"
                  className="accent-primary"
                  checked={spaceMode === 'existing'}
                  disabled={loading || Boolean(props.createdSpace)}
                  onChange={() => setSpaceMode('existing')}
                />
                迁移到已有团队空间
              </label>
            </fieldset>
            {spaceMode === 'existing' ? (
              <div className="space-y-3">
                <label htmlFor="bot-migration-target" className="text-sm font-medium">目标团队空间</label>
                <Select value={spaceId} onValueChange={setSpaceId}>
                  <SelectTrigger id="bot-migration-target" aria-label="目标空间">
                    <SelectValue placeholder="请选择目标空间" />
                  </SelectTrigger>
                  <SelectContent>
                    {spaces.map((space) => (
                      <SelectItem key={space.id} value={String(space.id)}>
                        {space.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  编辑 Bot 须同时具备目标空间访问权限和 Bot 编辑权限。
                </p>
              </div>
            ) : (
              <div className="space-y-5">
                <div className="space-y-2">
                  <label htmlFor="bot-migration-name" className="text-sm font-medium">新团队空间名称</label>
                  <Input
                    id="bot-migration-name"
                    maxLength={128}
                    disabled={loading || Boolean(props.createdSpace)}
                    value={teamName}
                    onChange={(event) => setTeamName(event.target.value)}
                    placeholder="请输入新团队空间名称"
                  />
                </div>
                <p className="m-0 text-sm leading-relaxed text-muted-foreground">将创建团队空间，添加成员后把 Bot 迁入该团队。</p>
                {props.migrationError ? <p role="alert" className="text-sm text-destructive">{props.migrationError}，请关闭后重试。</p> : null}
                {props.createdSpace ? <p className="text-sm text-muted-foreground">团队已创建，确认可继续添加成员及迁移。关闭后已创建的团队和已添加的成员会保留。</p> : null}
                <section className="space-y-4 border-t border-border pt-5" aria-label="新团队空间成员">
                  <p className="text-sm font-medium">新团队空间成员</p>
                  <p className="text-xs text-muted-foreground">{bot.ownerName || bot.ownerId} · Bot 负责人 / 团队空间管理员</p>
                  <UserSearchDropdown
                    disabled={loading || Boolean(props.migrationError)}
                    disabledUserIds={[bot.ownerId ?? '', ...migrationMembers.map((member) => member.userId)]}
                    onSelect={(user) => setMigrationMembers((items) =>
                      user.userId === bot.ownerId || items.some((item) => item.userId === user.userId)
                        ? items : [...items, { userId: user.userId, name: user.nickName || user.displayName || user.userId }])}
                  />
                  {migrationMembers.length > 0 ? <p className="text-sm font-medium">待添加成员</p> : null}
                  <div className="max-h-52 space-y-2 overflow-y-auto">
                    {migrationMembers.map((member) => (
                      <div key={member.userId} className="flex items-center justify-between gap-2 rounded-md border border-border px-3 py-2.5">
                        <span className="truncate text-sm">{member.name}（{member.userId}）</span>
                        <Button variant="ghost" size="icon" aria-label={`移除待添加成员 ${member.name}`}
                          disabled={loading || Boolean(props.addedMigrationMemberIds?.includes(member.userId))}
                          onClick={() => setMigrationMembers((items) => items.filter((item) => item.userId !== member.userId))}
                          leftIcon={<Trash2 className="size-4" />} />
                      </div>
                    ))}
                  </div>
                  <p className="text-xs text-muted-foreground">历史协作者默认带入，成员以普通空间成员身份加入，原 Bot 协作授权保留。未带入的协作者迁移后仍无法访问。</p>
                </section>
              </div>
            )}
          </div>
        ) : mode === 'request' ? (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">
              请说明申请原因。Owner 已开启自动通过时权限将立即生效，否则进入审批。
            </p>
            <Input
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              placeholder="申请原因"
              maxLength={512}
            />
          </div>
        ) : (
          <div className="space-y-4">
            <div className="flex items-start justify-between gap-4 rounded-lg border border-border p-4">
              <div className="min-w-0 flex-1">
                <p className="m-0 text-sm font-medium text-foreground">编辑权限申请自动通过</p>
                <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">
                  开启后，他人申请该 Bot 编辑权限时无需 Owner 审批，直接生效；关闭后需 Owner 手动审批。
                </p>
                {policyError ? <p className="m-0 mt-1 text-xs text-destructive">{policyError}</p> : null}
              </div>
              <Switch
                checked={Boolean(autoApproveEditorRequests)}
                disabled={loading || operation === 'policy' || Boolean(policyError)}
                aria-label={`${autoApproveEditorRequests ? '关闭' : '开启'}编辑权限申请自动通过`}
                onCheckedChange={(checked) => void props.onEditorRequestPolicyChange(checked)}
              />
            </div>
            <div className="flex items-center gap-2">
              <div className="relative min-w-0 flex-1">
                <Input
                  aria-label="搜索空间成员"
                  value={memberQuery}
                  disabled={loading || operation === 'add'}
                  placeholder="搜索空间成员姓名或工号"
                  onFocus={() => setMemberOpen(true)}
                  onChange={(event) => {
                    setMemberQuery(event.target.value);
                    setSelectedUser(undefined);
                    setMemberOpen(true);
                  }}
                  onBlur={() => setMemberOpen(false)}
                />
                {memberOpen ? (
                  <div className="absolute z-50 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-border bg-popover p-1 shadow-md">
                    {filteredMembers.length ? (
                      filteredMembers.map((member) => (
                        <Button
                          key={member.userId}
                          variant="ghost"
                          size="sm"
                          className="w-full justify-start"
                          onMouseDown={(event) => event.preventDefault()}
                          onClick={() => {
                            setSelectedUser(member);
                            setMemberQuery(member.name);
                            setMemberOpen(false);
                          }}
                        >
                          {member.name}（{member.userId}）
                        </Button>
                      ))
                    ) : (
                      <p className="m-0 p-2 text-xs text-muted-foreground">
                        {loading ? '加载空间成员中…' : '无可授权的空间成员'}
                      </p>
                    )}
                  </div>
                ) : null}
              </div>
              <Button
                variant="secondary"
                leftIcon={<Plus className="size-4" />}
                loading={operation === 'add'}
                disabled={!selectedUser}
                onClick={() =>
                  selectedUser &&
                  void props.onAddCollaborator(selectedUser.userId, selectedUser.name, 'admin').then((added) => {
                    if (added) {
                      setSelectedUser(undefined);
                      setMemberQuery('');
                    }
                  })
                }
              >
                添加
              </Button>
            </div>
            {selectedUser ? (
              <p className="m-0 text-xs text-muted-foreground">
                待添加：
                {selectedUser.name}（{selectedUser.userId}）
              </p>
            ) : null}
            {collaborators.length ? (
              collaborators.map((item) => (
                <div key={item.id} className="flex items-center gap-3 rounded-lg border border-border p-3">
                  <div className="min-w-0 flex-1">
                    <p className="m-0 text-sm font-medium">{item.name}</p>
                    <p className="m-0 text-xs text-muted-foreground">{item.userId}</p>
                  </div>
                  <Select
                    value={item.role}
                    disabled={operation === `update:${item.id}`}
                    onValueChange={(role) => void props.onUpdateCollaborator(item.id, role as BotCollaborator['role'])}
                  >
                    <SelectTrigger className="w-28" aria-label={`${item.name} 权限`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="member">可编辑</SelectItem>
                      <SelectItem value="admin">管理员</SelectItem>
                    </SelectContent>
                  </Select>
                  {operation === `update:${item.id}` ? (
                    <Loader2 aria-label="角色更新中" className="size-4 animate-spin text-primary" />
                  ) : null}
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label={`移除 ${item.name}`}
                    leftIcon={<Trash2 className="size-4" />}
                    loading={operation === `remove:${item.id}`}
                    disabled={Boolean(operation)}
                    onClick={() => void props.onRemoveCollaborator(item.id)}
                  />
                </div>
              ))
            ) : (
              <Empty compact title="暂无协作者" description="从当前空间成员中选择协作者。" />
            )}
          </div>
        )}
        <ModalFooter>
          <Button variant="secondary" disabled={operation === 'request' || (mode === 'space' && loading)} onClick={onClose}>
            {mode === 'authorize' ? '完成' : '取消'}
          </Button>
          {mode !== 'authorize' ? (
            <Button
              loading={operation === 'request'}
              disabled={
                loading ||
                Boolean(operation) ||
                (mode === 'space' ? (spaceMode === 'existing' ? !spaceId : !teamName.trim() || Boolean(props.migrationError)) : !reason.trim())
              }
              onClick={() =>
                void (mode === 'space'
                  ? spaceMode === 'existing'
                    ? props.onChangeSpace(Number(spaceId))
                    : props.onCreateTeamAndChangeSpace(teamName.trim(), migrationMembers)
                  : props.onRequestAccess(reason.trim()))
              }
            >
              {loading || operation === 'request' ? '处理中…' : mode === 'space' ? '确认变更' : '确认'}
            </Button>
          ) : null}
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
