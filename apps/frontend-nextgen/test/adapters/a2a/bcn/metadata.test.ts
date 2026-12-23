/**
 * bcn metadata tests —— 拼装器/出口守卫/鉴权头工厂钉板(spec D7/D8;任务组 5)。
 * ============================================================================
 * 单元面直指 metadata.ts:体积公式与 bcnlib proto_json.ts:30 jsonSize 同源
 * 镜像(转义占位归一/CJK 按字节计)、64KiB 阈值零漂移边界、键名保留规则表、
 * x-iam-token 头工厂逐请求取鲜(禁缓存)。provider 级 fail-closed 面(拒绝
 * 未占槽/零出站/onError 播报)在 provider.test.ts 载荷随行组。
 */
import {
  A2A_METADATA_KEY_INVALID_MESSAGE,
  A2A_METADATA_OVERSIZE_MESSAGE,
  assembleBcnMetadata,
  assertBcnMetadataShippable,
  BCN_METADATA_MAX_BYTES,
  bcnJsonSize,
  createBcnIamHeadersProvider,
} from '@/adapters/a2a/bcn';

/** 观察器:_deny/放行归一无条件 expect(jest 禁 catch 内条件 expect) */
function observeShippable(metadata: Record<string, unknown>): {
  thrown: boolean;
  reason?: string;
  message?: string;
} {
  try {
    assertBcnMetadataShippable(metadata as never);
    return { thrown: false };
  } catch (e) {
    const err = e as Error & { failure?: { reason?: string } };
    return { thrown: true, reason: err.failure?.reason, message: err.message };
  }
}

// ─── 默认拼装器(键名沿 WS 时代:零翻译成本)─────────────────────────────

describe('默认拼装器(assembleBcnMetadata)', () => {
  it('空载荷 → 空对象(provider 侧不随行 metadata 字段)', () => {
    expect(assembleBcnMetadata({ query: 'q' })).toEqual({});
  });

  it('resourceReferences/promptFileRefs/panelContext 随行;空数组忽略', () => {
    const refs = [{ uri: 'file://f1' }];
    const panel = { open: true };
    expect(
      assembleBcnMetadata({
        query: 'q',
        resourceReferences: refs,
        promptFileRefs: [], // 空引用列表忽略
        panelContext: panel,
      }),
    ).toEqual({ resourceReferences: refs, panelContext: panel });
  });
});

// ─── 体积公式(bcnlib proto_json.ts:22/30 同源镜像)───────────────────────

describe('体积公式(bcnJsonSize)', () => {
  it('CJK 按字节计(非字符数)', () => {
    expect(bcnJsonSize({ k: '中' })).toBe(
      new TextEncoder().encode('{"k":"中"}').length,
    );
  });

  it('转义序列按服务端解码占位归一(b/f/n/r/t 折算六字符占位)', () => {
    // JSON.stringify 产出字面 \t 两字符;bcn 归一为 \u0000 六字符——与 wire
    // 侧 jsonSize 同公式,否则"本地放行、服务端拒单"双口径裂缝
    expect(bcnJsonSize({ k: 'x\ty' })).toBe(
      new TextEncoder().encode('{"k":"x\\u0000y"}').length,
    );
    // \" 与 \\ 保留两字符不动
    expect(bcnJsonSize({ k: 'a"b' })).toBe(
      new TextEncoder().encode(`{"k":"a\\"b"}`).length,
    );
  });
});

// ─── 64KiB 出口守卫(阈值与 bcnlib proto_json.ts:238 零漂移)───────────────

describe('64KiB 出口守卫(assertBcnMetadataShippable)', () => {
  it('恰在阈值放行;+1 字节 = typed 拒绝 metadata_oversize', () => {
    // ASCII 单字符填充线性:'' 空串的序列化 + pad = 总字节数,解出恰阈值
    expect(BCN_METADATA_MAX_BYTES).toBe(65_536);
    const baseSize = bcnJsonSize({ panelContext: { pad: '' } });
    const pad = BCN_METADATA_MAX_BYTES - baseSize;
    expect(pad).toBeGreaterThan(0);
    expect(() =>
      assertBcnMetadataShippable({ panelContext: { pad: 'x'.repeat(pad) } }),
    ).not.toThrow();
    let oversize: Error | undefined;
    try {
      assertBcnMetadataShippable({
        panelContext: { pad: 'x'.repeat(pad + 1) },
      });
    } catch (e) {
      oversize = e as Error;
    }
    expect(oversize).toMatchObject({
      message: A2A_METADATA_OVERSIZE_MESSAGE,
      failure: { kind: 'rpc', reason: 'metadata_oversize' },
    });
  });

  it('守卫先检体积后检键名(同对象双违规以体积面收口)', () => {
    const both = {
      bcn_private: 'x'.repeat(BCN_METADATA_MAX_BYTES),
    };
    let caught: Error | undefined;
    try {
      assertBcnMetadataShippable(both);
    } catch (e) {
      caught = e as Error;
    }
    expect(caught).toMatchObject({ message: A2A_METADATA_OVERSIZE_MESSAGE });
  });
});

// ─── 键名保留规则(bcnlib proto_json.ts:240-243)──────────────────────────

describe('键名保留规则(outbound:bcn 前缀禁写,含 : 须 URI 形态)', () => {
  for (const [key, legal] of [
    ['bcn', false], // 纯保留键($ 分支)
    ['bcn_private', false], // bcn_ 前缀
    ['BCN_UP', false], // 大小写不敏感
    ['weird:key', false], // 含 : 非 URI
    ['https://a/b', true], // URI 形态放行
    ['urn:foo', true], // urn 前缀放行
    ['panelContext', true], // 普通键放行
  ] as const) {
    it(`键 ${key} → ${legal ? '放行' : 'typed 拒绝 metadata_key_invalid'}`, () => {
      expect(observeShippable({ [key]: 1 })).toMatchObject(
        legal
          ? { thrown: false }
          : {
              thrown: true,
              reason: 'metadata_key_invalid',
              message: A2A_METADATA_KEY_INVALID_MESSAGE,
            },
      );
    });
  }
});

// ─── x-iam-token 头工厂(D8 header 路线)────────────────────────────────

describe('x-iam-token 头工厂(createBcnIamHeadersProvider)', () => {
  it('逐请求取鲜不缓存;undefined → 空头集(匿名态照常出站)', async () => {
    const queue: Array<string | undefined> = ['t1', undefined, 't2'];
    let calls = 0;
    const getToken = (): Promise<string | undefined> => {
      calls += 1;
      return Promise.resolve(queue.shift());
    };
    const headersProvider = createBcnIamHeadersProvider(getToken);
    expect(await headersProvider()).toEqual({ 'x-iam-token': 't1' });
    expect(await headersProvider()).toEqual({}); // 不缓存上一值
    expect(await headersProvider()).toEqual({ 'x-iam-token': 't2' });
    expect(calls).toBe(3); // 每请求各取一次
  });
});
