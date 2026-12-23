/**
 * bcn/ 出口 —— BCN 0.2 方言 A2A 传输(与冻结的 v3/旧 a2a 路径零接触)。
 * ============================================================================
 * 目录成员由 test/adapters/a2a/bcn/hostDir.test.ts 钉板(知情清单增删须过
 * 评审):当前 = card.ts / dialect.ts / index.ts / metadata.ts / model.ts /
 * port.ts / provider.ts / recovery.ts / transport.ts / translate.ts;后续
 * 任务组按清单登记追加(见 openspec change add-bcn-a2a-chat-provider)。
 * 宿主接线(子开关分叉 + provider 工厂注入,任务组 6)落 bootstrap.ts 缝隙
 * 消费本出口(transport.ts + dialect.ts),不新增宿主文件。
 */
export * from './card';
export * from './dialect';
export * from './metadata';
export * from './model';
export * from './port';
export * from './provider';
export * from './recovery';
export * from './transport';
export * from './translate';
