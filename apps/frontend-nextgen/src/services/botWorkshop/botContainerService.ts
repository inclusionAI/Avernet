import {
  listBotContainers,
  restartBotContainer,
  type BotContainerDto,
  type BotContainerListDto,
  type BotContainerStatus,
} from '@/services/backendApi/bots/botContainerController';

export type ContainerInstanceStatus = BotContainerStatus;

export interface ContainerInstance {
  id: string;
  node?: string;
  cpu?: string;
  memory?: string;
  status: ContainerInstanceStatus;
  internalStatus?: string;
  engine: string;
  provider?: string;
  providerInstanceId?: string;
  createdAt?: string;
}

export interface ContainerSnapshot {
  botId: string;
  summary: { total: number; healthy: number; abnormal: number; restarting: number; unknown: number };
  instances: ContainerInstance[];
}

/**
 * 实例展示名：`instance-xxxxxx-xxxx`（id 尾 6 位 + 倒数 7-10 位）。
 * 与老前端 `apps/frontend` DeviceInstanceTypes.formatInstanceName 逐字符一致——
 * 同一 device（ContainerInstance.id ≡ 老前端 device_uuid）在两版前端展示相同名称。
 * 基于逻辑 id 自身特征派生，不依赖列表顺序，跨渲染稳定；物理沙箱 id
 * （providerInstanceId）仅作为元信息展示，不参与该名称派生。
 */
export function formatInstanceName(id: string): string {
  const suffix = id.slice(-6);
  const seq = id.slice(-10, -6);
  return `instance-${suffix}-${seq}`;
}

function optionalText(value: string | null | undefined) {
  return value?.trim() || undefined;
}

function mapInstance(item: BotContainerDto): ContainerInstance {
  return {
    id: item.id,
    node: optionalText(item.node),
    cpu: optionalText(item.cpu),
    memory: optionalText(item.memory),
    status: item.status,
    internalStatus: optionalText(item.internal_status),
    engine: item.engine,
    provider: optionalText(item.provider),
    providerInstanceId: optionalText(item.provider_instance_id),
    createdAt: optionalText(item.created_at),
  };
}

function mapSnapshot(dto: BotContainerListDto): ContainerSnapshot {
  return { botId: dto.bot_id, summary: dto.summary, instances: dto.instances.map(mapInstance) };
}

export const botContainerService = {
  /** ownerId: Bot 拥有者工号,分享/协作场景按拥有者圈定查找范围(自己的 Bot 传本人同值)。
   *  options.suppressErrorNotification: 发布进度弹窗等只读场景传 true,容器不可查(如部署中
   *  容器态非有效)时不弹全局错误,由调用方 catch 静默降级。 */
  async list(
    botId: string,
    userId: string,
    ownerId?: string,
    options?: { suppressErrorNotification?: boolean },
  ): Promise<ContainerSnapshot> {
    const response = await listBotContainers(botId, userId, ownerId, options);
    if (!response.data) throw new Error('容器实例数据不可用');
    return mapSnapshot(response.data);
  },
  async restart(botId: string, instanceId: string, userId: string) {
    const response = await restartBotContainer(botId, instanceId, userId);
    if (!response.data?.accepted) throw new Error('实例重启未被接受');
  },
};
