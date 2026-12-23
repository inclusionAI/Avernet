/**
 * bcn card —— 合成卡拼装器 slot + 声明面校验钉板(spec D6;任务组 6.2/6.4)。
 * ============================================================================
 * 拼装面:URL 注入位(supportedInterfaces[0].url = 终结地址,SDK client.agent
 * 的 candidate 过滤面:JSONRPC/1.0)+ declaredExtensions slot(9.1 定稿前默认
 * = EXT_HITL_V1 declared-only)。校验面:fail-closed 表(missing_hitl_extension
 * 接管 bcN 的 HITL 启用前置;streaming 声明缺位接管 STREAM;接口面接管全部)。
 */
import {
  assembleBcnAgentCard,
  validateBcnCardDeclarations,
} from '@/adapters/a2a/bcn';
import { EXT_HITL_V1 } from '@/adapters/a2a/bcn';
import { Scenario } from '@avernet/a2a-chat-client';

describe('合成卡拼装器(assembleBcnAgentCard,D6:取代网络探测)', () => {
  it('URL 注入位落在 supportedInterfaces[0];声明面缺省 = EXT_HITL_V1 declared-only', () => {
    const card = assembleBcnAgentCard({ rpcUrl: 'https://bcn.example.com/rpc' });
    expect(card.supportedInterfaces).toEqual([
      { url: 'https://bcn.example.com/rpc', protocolBinding: 'JSONRPC', protocolVersion: '1.0' },
    ]);
    expect(card.capabilities?.streaming).toBe(true);
    expect(card.capabilities?.extensions).toEqual([{ uri: EXT_HITL_V1 }]);
  });

  it('declaredExtensions slot 覆盖:后端合同下发面(9.1)注入时原样随行', () => {
    const declared = [{ uri: EXT_HITL_V1 }, { uri: 'urn:custom:ext' }];
    const card = assembleBcnAgentCard({
      rpcUrl: 'https://bcn.example.com/rpc',
      declaredExtensions: declared,
    });
    expect(card.capabilities?.extensions).toEqual(declared);
  });
});

describe('声明面校验(validateBcnCardDeclarations,fail-closed 前置门)', () => {
  it('缺省拼装全过(现行为已核实必需声明——生产缺省面必须放行)', () => {
    const card = assembleBcnAgentCard({ rpcUrl: 'https://bcn.example.com/rpc' });
    expect(
      validateBcnCardDeclarations(card).every((r) => r.ok),
    ).toBe(true);
  });

  it('HITL 声明缺位(下发面失真)→ missing_hitl_extension,会话留 v3 面', () => {
    const card = assembleBcnAgentCard({
      rpcUrl: 'https://bcn.example.com/rpc',
      declaredExtensions: [], // slot 覆盖掉 HITL 声明 = fail-closed 命中面
    });
    const results = validateBcnCardDeclarations(card).filter((r) => !r.ok);
    expect(results).toEqual([
      { scenario: Scenario.HITL, ok: false, reason: 'missing_hitl_extension' },
    ]);
  });

  it('无 JSONRPC/1.0 candidate 接口面 → 全场景 no_jsonrpc_interface(SDK agent() 同判据)', () => {
    const card = assembleBcnAgentCard({ rpcUrl: 'https://bcn.example.com/rpc' });
    const broken = {
      ...card,
      supportedInterfaces: [
        { url: 'https://bcn.example.com/rpc', protocolBinding: 'GRPC' },
      ],
    };
    expect(validateBcnCardDeclarations(broken).every((r) => !r.ok && r.reason === 'no_jsonrpc_interface')).toBe(true);
  });

  it('streaming 声明缺位 → NOT STREAM(与 pkg 场景面同 reason 词)', () => {
    const card = assembleBcnAgentCard({ rpcUrl: 'https://bcn.example.com/rpc' });
    expect(validateBcnCardDeclarations({ ...card, capabilities: { streaming: false } })).toEqual(
      expect.arrayContaining([
        { scenario: Scenario.STREAM, ok: false, reason: 'not_streaming' },
      ]),
    );
  });
});
