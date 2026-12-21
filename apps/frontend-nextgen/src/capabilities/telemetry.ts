/**
 * SPM 埋点上报 adapter（add-spm-tracking）。
 * 开源侧消费方只经 `Tracert` facade（src/utils/tracert.ts）传「语义点位常量」
 * （src/tracking/points.ts 声明，值为平台注册的中文点位名），不出现任何 SPM 码；
 * Open Core 默认 no-op（不上报、不加载任何 SDK），internal overlay 注入真实实现
 * （语义常量 → c/d 码映射由 overlay 的 src/internal/tracking 维护，经 window.Tracert 上报）。
 * 接口必须全同步吞错：埋点失败绝不影响业务主流程。
 */
export interface TrackerAdapter {
  /** 手动点击上报；params 为平台点位注册过的扩展参数（bot_id/session_id 等）。 */
  click: (pointKey: string, params?: Record<string, unknown>) => void;
  /** 手动/区块曝光上报；页面级 PV 由 B 位机制自动采集，不走本接口。 */
  expo: (pointKey: string, params?: Record<string, unknown>) => void;
  /** 运行期重配（如临时切换 B 位；常规流程由插件按路由 spmBPos 自动维护，业务不主动调用）。 */
  config: (options: Record<string, unknown>) => void;
}

/**
 * 性能打点桥。消费方按"事实回执"语义调用：动作发起/首反馈/终结、核心数据可用、
 * 核心元素就绪；耗时统计、采样、预算判定、归因全部由 capability 实现方自持。
 * 接口必须全同步吞错：打点绝不影响业务主流程（对齐 `TrackerAdapter` 契约）。
 *
 * - `actionStart` 返回 null = 采集未启用/本导航未命中采样，调用方后续可安全省略所有标记。
 * - 句柄对消费方不透明；一次动作生命周期内持有并回传即可。
 */
export interface PerfTelemetry {
  /**
   * 交互动作开始（如 'send_msg'；action 为产品语义常量）。返回动作句柄或 null。
   * dims：产品维度切分（入口/标注等，进 business_dims 只做看板切分）——与
   * sessionKey 的推断语义分开（sessionKey 参与会话视角归因）。
   * engine/botKind：发起时已知的 Bot 引擎与服务形态（'openclaw'|'teclaw'|
   * 'claude_code' / 'service'|'non-service'），供"按引擎/服务切分"的看板维度；
   * 缺省不注入，实现方不作推测。
   */
  actionStart: (
    action: string,
    context?: {
      sessionKey?: string;
      dims?: Record<string, string | number | boolean>;
      engine?: string;
      botKind?: 'service' | 'non-service';
    },
  ) => string | null;
  /** 声明该动作伴随流式响应（实现方据此观测流时延；无流动作不调）。 */
  markStreamExpected: (handle: string) => void;
  /**
   * UI 观测级流相位回执：dispatched（发送时刻）/ first-chunk（首条对方消息增量）/
   * completed（请求终了）。WS 传输场景网络层不可见时的流时延兜底口径；
   * fetch-SSE 场景由实现方仲裁（网络精度优先，UI 相位让位，不会双计）。
   * 时刻由实现方自取，消费方只报语义相位。
   */
  markStreamPhase: (handle: string, phase: 'dispatched' | 'first-chunk' | 'completed') => void;
  /** 首个可见反馈（用户可感知的 UI 变化，如消息上屏）。 */
  markFirstFeedback: (handle: string) => void;
  /** 动作终结。failStage 为实现方约定的失败分段词表（如 'request' | 'render'）。 */
  actionEnd: (handle: string, terminal: 'success' | 'failed' | 'cancelled', failStage?: string) => void;
  /**
   * 最终正文渲染完成回执（Q0"完整回复"口径的 response_visible_end 端内侧）。
   * 幂等：首个有效调用置值，后续 no-op；须在动作终结前调用（终结后传出 no-op）。
   */
  markBodyRenderComplete: (handle: string) => void;
  /** 核心数据接口成功回执：业务确认数据"真的可用"时调（空态也须确认过请求成功）。 */
  markRequestReady: (key: string) => void;
  /** 核心元素渲染就绪回执（键由消费方按页面语义命名，实现方按契约集匹配）。 */
  markElementReady: (key: string) => void;
  /**
   * 声明流式正文渲染根（消息列表容器，send 动作的正文观察由实现方自动开合）。
   * ref callback 语义：node 非空即登记；实现方自持"最新根"策略处理多实例与卸载
   * （观察生命周期不归消费方管理，卸载传 null 由实现方择策处理）。
   */
  markStreamBodyRoot: (root: Element | null) => void;
}
