import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { parse, stringify } from 'yaml'
import type { WorkflowNode } from '@avernet/clawweb-shared/web/types'
import NodePropertyPanel from '../NodePropertyPanel'
import { createEditorNode, NODE_CATALOG } from '../../editor/nodeCatalog'
import { EXECUTOR_TYPES, useEditorStore, validateSpec } from '../../editor/store'
import { parseWorkflowYaml } from '../../editor/yamlDraft'
import { notificationConfigError, isNotificationRecipientTemplate } from '../../editor/notificationValidation'
import { validateYaml } from '../../../server/validators/workflow-validator'

const executor = () => ({ type: 'notification', title: '流程检查通知', recipients: { users: [{ empId: 'test-person', name: '收件人 A' }], groups: [{ conversationId: 'test-group', name: '通知测试群' }] } })
const current = () => useEditorStore.getState().spec!.nodes[0]
function load(config: Record<string, unknown> = executor()) {
  const node: WorkflowNode = { id: 'inform', title: '通知节点', phase: 'P1', executor: config as WorkflowNode['executor'] }
  useEditorStore.getState().loadSpec({ id: 'notification-workflow', title: '通知测试流程', version: '1', nodes: [node] })
  useEditorStore.getState().selectNode(node.id)
  return render(<NodePropertyPanel />)
}
const edit = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const apply = (label: string) => fireEvent.click(screen.getByRole('button', { name: `应用 ${label}` }))
beforeEach(() => { useEditorStore.getState().reset({ force: true }); vi.spyOn(window, 'confirm').mockReturnValue(true) })
afterEach(() => { cleanup(); useEditorStore.getState().reset({ force: true }); vi.restoreAllMocks() })

describe('minimal notification editor', () => {
  it('adds a public empty palette node with no invented recipients or approval semantics', () => {
    expect(NODE_CATALOG.find(item => item.type === 'notification')?.label).toBe('通知')
    expect(EXECUTOR_TYPES).toContain('notification')
    const node = createEditorNode('notification')
    expect(node.executor).toEqual({ type: 'notification', title: '' })
    load(node.executor)
    expect(screen.queryByLabelText('审批人配置')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('通过规则')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('审批渠道')).not.toBeInTheDocument()
    expect(useEditorStore.getState().validationErrors).toContainEqual(expect.objectContaining({ type: 'missing-config' }))
  })

  it('viewing preserves omitted optional fields; structured people and group edits preserve the other channel', () => {
    const original = executor()
    load(original)
    expect(current().executor).toEqual(original)
    for (const key of ['summary', 'fields', 'content']) expect(current().executor).not.toHaveProperty(key)
    edit('通知标题', '更新后的消息标题')
    edit('通知摘要（可选）', '摘要')
    edit('通知正文（可选）', '正文\n第二行')
    edit('通知字段（可选）', '[{"label":"检查结果","value":"完成"}]')
    apply('通知字段（可选）')
    edit('收件人员（people）', '[{"empId":"another-person","name":"收件人 B"}]')
    apply('收件人员（people）')
    expect(current().executor).toMatchObject({ title: '更新后的消息标题', summary: '摘要', content: '正文\n第二行', fields: [{ label: '检查结果', value: '完成' }],
      recipients: { users: [{ empId: 'another-person', name: '收件人 B' }], groups: original.recipients.groups } })
    expect(useEditorStore.getState().validationErrors).toEqual([])
  })

  it('supports whole-template recipients without evaluating or converting them, with confirmations for replacement', () => {
    load()
    fireEvent.change(screen.getByLabelText('收件人员（people）配置方式'), { target: { value: 'template' } })
    expect(window.confirm).toHaveBeenCalled()
    edit('收件人员（people）模板', '{{params.people}}')
    fireEvent.change(screen.getByLabelText('收件群（groups）配置方式'), { target: { value: 'template' } })
    edit('收件群（groups）模板', '{{nodeOutput.lookup.groups}}')
    expect(current().executor.recipients).toEqual({ users: '{{params.people}}', groups: '{{nodeOutput.lookup.groups}}' })
    expect(useEditorStore.getState().validationErrors).toEqual([])
    edit('收件群（groups）模板', 'prefix {{params.groups}}')
    expect(screen.getByRole('alert')).toHaveTextContent('完整')
    expect(useEditorStore.getState().validationErrors).toContainEqual(expect.objectContaining({ type: 'missing-config', message: expect.stringContaining('模板') }))
  })

  it('does not replace a nonempty recipient list when the user cancels mode switching', () => {
    const original = executor()
    load(original)
    vi.mocked(window.confirm).mockReturnValueOnce(false)
    fireEvent.change(screen.getByLabelText('收件人员（people）配置方式'), { target: { value: 'template' } })
    expect(current().executor).toEqual(original)
    expect(screen.queryByLabelText('收件人员（people）模板')).not.toBeInTheDocument()
  })

  it('keeps malformed fields and recipient JSON as unapplied drafts, never erasing the last valid config', () => {
    const original = executor()
    load(original)
    edit('收件人员（people）', '[{"empId":"missing-name"}]')
    expect(screen.getByRole('button', { name: '应用 收件人员（people）' })).toBeDisabled()
    expect(current().executor).toEqual(original)
    fireEvent.click(screen.getByRole('button', { name: '放弃 收件人员（people）' }))
    edit('通知字段（可选）', '[{"label":"missing-value"}]')
    expect(screen.getByRole('button', { name: '应用 通知字段（可选）' })).toBeDisabled()
    expect(current().executor).not.toHaveProperty('fields')
  })

  it('locks recipient modes, template text and JSON when dev edit access becomes read-only', () => {
    const original = { ...executor(), recipients: { users: '{{params.users}}', groups: executor().recipients.groups } }
    load(original)
    act(() => useEditorStore.getState().setEditAccess({ workflowId: 'notification-workflow', canEdit: false }))
    for (const label of ['收件人员（people）配置方式', '收件群（groups）配置方式', '收件人员（people）模板']) {
      expect(screen.getByLabelText(label)).toBeDisabled()
    }
    expect(screen.getByLabelText('收件群（groups）')).toHaveAttribute('readonly')
    const before = useEditorStore.getState()
    edit('收件人员（people）模板', '{{params.changed}}')
    fireEvent.change(screen.getByLabelText('收件人员（people）配置方式'), { target: { value: 'list' } })
    edit('收件群（groups）', '[]')
    expect(current().executor).toEqual(original)
    expect(useEditorStore.getState().pendingEdits).toEqual(before.pendingEdits)
    expect(useEditorStore.getState().isDirty).toBe(false)
    expect(useEditorStore.getState().canUndo).toBe(false)
    expect(window.confirm).not.toHaveBeenCalled()
  })

  it('roundtrips arrays, whole templates and optional omissions through real YAML import/store/public validation', () => {
    for (const config of [executor(), { ...executor(), summary: '', content: '正文', fields: [{ label: '结果', value: '' }], recipients: { users: '{{params.users}}', groups: [] } }]) {
      useEditorStore.getState().reset({ force: true })
      const source = { id: 'notification-workflow', title: '通知测试流程', version: '1', nodes: [{ id: 'inform', title: '通知节点', phase: 'P1', executor: config }] }
      const yaml = stringify(source)
      const parsed = parseWorkflowYaml(yaml)
      expect(validateSpec(parsed)).toEqual([])
      expect(validateYaml(yaml).valid).toBe(true) // standalone public normalizer has no executor literal allowlist
      useEditorStore.getState().importYaml(parsed)
      expect(parse(stringify(useEditorStore.getState().spec))).toEqual(source)
      expect(current().executor).toEqual(config)
    }
  })
})

describe('notification author validation parity with v1 structured-value contract', () => {
  it.each(['{{params.users}}', '\n {{nodeOutput.lookup.groups[0].targets}} \t', '{{params.users | default: workflowData.backupUsers}}'])('accepts supported whole template %s', value => {
    expect(isNotificationRecipientTemplate(value)).toBe(true)
    expect(notificationConfigError({ ...executor(), recipients: { users: value } })).toBeNull()
  })
  it.each(['{{ params.users }}', '{{}}', '{{params.users}} trailing', '{{params.users}}{{params.groups}}', '{{lookup()}}', '{{params.users + params.other}}', '{{params.users | default: []}}'])('rejects unsupported template %s', value => {
    expect(isNotificationRecipientTemplate(value)).toBe(false)
    expect(notificationConfigError({ ...executor(), recipients: { users: value } })).not.toBeNull()
  })
  it.each([
    { title: '' }, { recipients: {} }, { recipients: { users: [], groups: [] } },
    { recipients: { users: [{ empId: 'id', name: '' }] } }, { fields: [{ label: '', value: 'value' }] },
    { recipients: { users: Array.from({ length: 51 }, () => ({ empId: 'same', name: 'A' })), groups: Array.from({ length: 50 }, () => ({ conversationId: 'same', name: 'G' })) } },
    { approvers: [] }, { approvalPolicy: 'all' },
  ])('rejects invalid authored config without mutating it: %j', patch => {
    const source = { ...executor(), ...patch }
    const original = structuredClone(source)
    expect(notificationConfigError(source)).not.toBeNull()
    expect(source).toEqual(original)
  })
})
