export const hardeningSteps = [
  { title: 'Skill 信息确认', hint: '核对目标技能、Bot 与配置', description: '核对技能信息，准备本次加固的基线版本。' },
  { title: 'Skill 诊断', hint: '定位风险与需要改进的问题', description: '查看技能诊断输出，明确需要解决的问题。' },
  { title: '异常问题交互', hint: '有疑问时补充信息、确认方向', description: '补充缺失信息，确认异常问题与处理方向。' },
  { title: 'Skill 加固执行', hint: '按确认的目标完善技能', description: '执行加固，跟踪修改过程与阶段输出。' },
  { title: '新版 Skill 验收', hint: '查看版本差异，决定是否采纳', description: '查看版本差异，审阅后决定是否接受并应用。' },
] as const
