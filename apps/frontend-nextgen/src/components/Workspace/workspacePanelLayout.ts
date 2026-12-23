/** 聊天右侧临时面板共用宽度口径；新 key 避免历史面板各自的旧宽度覆盖统一默认值。 */
export const WORKSPACE_RIGHT_PANEL_LAYOUT = {
  minWidth: 320,
  // 800:容纳 pptx 预览渲染文档(760px 底宽 + 20px×2 body padding)完整展示,免除横向
  // 滚动(2026-12-22 资源管理面板验收反馈);小屏由 WORKSPACE_SIDEBAR_MAX_RATIO(50%)
  // 动态钳制兜底,不会盖过半幅。
  maxWidth: 800,
  defaultWidth: 380,
  storageKey: 'teamclaw:workspace-right-panel-width',
} as const;
