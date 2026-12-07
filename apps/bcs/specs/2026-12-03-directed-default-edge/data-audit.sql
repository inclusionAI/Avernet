-- data-audit.sql — 关系存量数据审计（只读）
--
-- 配套 spec.md §5。每段对应一个 DA-n 类别。全部是 SELECT，不修改任何数据。
-- 方言：MySQL 8（使用 CTE；现有 ETL 已依赖窗口函数）。
-- 运行环境：只读从库。跨表比较一律用 CAST(... AS BINARY)，原因有二：
--   * edge_grants / permission_profiles / permission_requests 的 actor 列是
--     utf8mb4_0900_bin（044 迁移），bcs_friendships / bcs_actor_relations /
--     bcs_group_participants 不一定是，直接比较可能报 illegal mix of collations；
--   * 与应用侧 normalize_pair 的字节序保持一致。
--   这样写会放弃部分索引，所以只在从库离线跑。
-- 验证情况（2026-12-07 修订后重跑）：只在 MariaDB 10.11 上用构造数据跑通。
--   表结构用迁移 001、014、036 建立（collation 换成 utf8mb4_bin），每个类别都有能命中的数据。
--   本次新增覆盖：悬空 profile 引用、originator_policy_type 不是 any、退役与不存在的端点。
--   这只说明语法和逻辑在构造数据上成立；尚未在 MySQL 8、OceanBase 或生产从库上运行，
--   不能据此断言生产存在这些数据。
-- 参数：如只看一个环境，在每段的 WHERE 里加 env 过滤（例如 AND a.env = 'prod'）。
-- Human 标识：actor id 以 'human_' 开头（MySQL 的 LIKE 中 '\_' 表示字面下划线）。
--
-- 有效有向 default 边 E(A→B)（spec §3.1）的定义：
--   edge_grants.grant_kind = 'permission_profile' AND status = 'approved'
--   AND originator_policy_type = 'any'（2026-12-07 补齐，与 spec §3.1 一致）
--   AND grant_ref_id = B 当前 active default（is_default = 1 AND status = 'active'，同 env）。
--   rules / originator_policy_data 的 NULL 约束要等 spec §3.1 定稿后再并入。
-- 下面每段都内联同一个 CTE `dflt`。MySQL 的 CTE 只在本条语句内有效，所以每段重复一次。

-- =========================================================================
-- DA-0 总览：各环境有效 default 边数，按 Human→Bot / Bot→Bot 拆分
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT env,
       SUM(from_id LIKE 'human\_%')     AS human_to_bot,
       SUM(from_id NOT LIKE 'human\_%') AS bot_to_bot
FROM dflt
GROUP BY env;

-- =========================================================================
-- DA-1 Bot↔Bot 半边：A→B 有效，B→A 不存在或不是有效 default 边
-- 现在被掩盖的原因：has_friend_edge / list_friends 按任一方向判定；A2A 和群读 bcs_friendships。
-- 严格化后：B→A 方向不通。
-- 来源判断（2026-12-07 补充）：开放 L1（spec §6 P4）之前，代码里没有任何路径会产生
--   Bot→Bot 单边。建边只有 Connect 成对写（connect.rs:683/707），两条撤销路径都撤两个方向
--   （lifecycle.rs:538、:639），ETL 也是成对写，不存在单方向撤销的请求类型。
--   所以 P4 之前本段每一行都是失败残留或人工写入；P4 之后没有来源字段，无法再与合法单边区分。
-- 辅助列：
--   reverse_raw_status   反向原始行的状态（NULL 表示不存在；'revoked' 可能是有意撤销）
--   has_legacy_pair      旧表里是否有这一对
--   has_approved_connect 是否有 approved 的 connect 请求（任一方向）
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id, g.gmt_create
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT a.env, a.from_id, a.to_id, a.id AS edge_id, a.gmt_create,
       (SELECT GROUP_CONCAT(DISTINCT r.status)
          FROM edge_grants r
         WHERE r.env = a.env AND r.from_id = a.to_id AND r.to_id = a.from_id
           AND r.grant_kind = 'permission_profile') AS reverse_raw_status,
       EXISTS (SELECT 1 FROM bcs_friendships f
                WHERE CAST(f.env AS BINARY) = CAST(a.env AS BINARY)
                  AND CAST(f.left_bot AS BINARY) = CAST(IF(CAST(a.from_id AS BINARY) <= CAST(a.to_id AS BINARY), a.from_id, a.to_id) AS BINARY)
                  AND CAST(f.right_bot AS BINARY) = CAST(IF(CAST(a.from_id AS BINARY) <= CAST(a.to_id AS BINARY), a.to_id, a.from_id) AS BINARY)
       ) AS has_legacy_pair,
       EXISTS (SELECT 1 FROM permission_requests q
                WHERE q.env = a.env AND q.request_kind = 'connect' AND q.status = 'approved'
                  AND ((q.from_id = a.from_id AND q.to_id = a.to_id)
                    OR (q.from_id = a.to_id AND q.to_id = a.from_id))
       ) AS has_approved_connect
FROM dflt a
LEFT JOIN dflt b
  ON b.env = a.env AND b.from_id = a.to_id AND b.to_id = a.from_id
WHERE a.from_id NOT LIKE 'human\_%'
  AND b.id IS NULL
ORDER BY a.env, a.from_id, a.to_id;

-- =========================================================================
-- DA-2 旧表 bcs_friendships 有这一对，但 edge_grants 两个方向不全
-- 现在被掩盖的原因：FriendCore::are_friends / try_are_friends 只读旧表（G-1/G-4/G-9/G-10/G-14）。
-- 严格化后：收紧，原来通的不通了。
-- DA-2a 是 Bot↔Bot（要求两条边）；DA-2b 是含 Human 的对（要求 Human→Bot 一条边）。
-- =========================================================================
-- DA-2a
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT x.* FROM (
  SELECT f.env, f.left_bot, f.right_bot, f.gmt_create,
         EXISTS (SELECT 1 FROM dflt d
                  WHERE CAST(d.env AS BINARY) = CAST(f.env AS BINARY)
                    AND CAST(d.from_id AS BINARY) = CAST(f.left_bot AS BINARY)
                    AND CAST(d.to_id AS BINARY) = CAST(f.right_bot AS BINARY)) AS left_to_right,
         EXISTS (SELECT 1 FROM dflt d
                  WHERE CAST(d.env AS BINARY) = CAST(f.env AS BINARY)
                    AND CAST(d.from_id AS BINARY) = CAST(f.right_bot AS BINARY)
                    AND CAST(d.to_id AS BINARY) = CAST(f.left_bot AS BINARY)) AS right_to_left
  FROM bcs_friendships f
  WHERE f.left_bot NOT LIKE 'human\_%' AND f.right_bot NOT LIKE 'human\_%'
) x
WHERE x.left_to_right = 0 OR x.right_to_left = 0
ORDER BY x.env, x.left_bot, x.right_bot;

-- DA-2b
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT h.env, h.human_id, h.bot_id
FROM (
  SELECT f.env,
         IF(f.left_bot LIKE 'human\_%', f.left_bot, f.right_bot) AS human_id,
         IF(f.left_bot LIKE 'human\_%', f.right_bot, f.left_bot) AS bot_id
  FROM bcs_friendships f
  WHERE (f.left_bot LIKE 'human\_%') <> (f.right_bot LIKE 'human\_%')
) h
WHERE NOT EXISTS (SELECT 1 FROM dflt d
                   WHERE CAST(d.env AS BINARY) = CAST(h.env AS BINARY)
                     AND CAST(d.from_id AS BINARY) = CAST(h.human_id AS BINARY)
                     AND CAST(d.to_id AS BINARY) = CAST(h.bot_id AS BINARY))
ORDER BY h.env, h.human_id;

-- =========================================================================
-- DA-3 edge_grants 两个方向都有效，但旧表没有这一对（Bot↔Bot 的 writeback 失败只打 warn）
-- 现状：A2A 和群一直拒绝，admission 和列表却放行。
-- 严格化后：放宽，原来 A2A 不通的变通。
-- 每对只输出一次（from < to，按字节序）。
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT a.env, a.from_id AS bot_a, a.to_id AS bot_b
FROM dflt a
JOIN dflt b ON b.env = a.env AND b.from_id = a.to_id AND b.to_id = a.from_id
WHERE a.from_id NOT LIKE 'human\_%' AND a.to_id NOT LIKE 'human\_%'
  AND CAST(a.from_id AS BINARY) < CAST(a.to_id AS BINARY)
  AND NOT EXISTS (SELECT 1 FROM bcs_friendships f
                   WHERE CAST(f.env AS BINARY) = CAST(a.env AS BINARY)
                     AND CAST(f.left_bot AS BINARY) = CAST(a.from_id AS BINARY)
                     AND CAST(f.right_bot AS BINARY) = CAST(a.to_id AS BINARY))
ORDER BY a.env, a.from_id;

-- =========================================================================
-- DA-4 approved 的 profile 或 rules 边，但不满足 E 的定义
-- 现在被掩盖的原因：is_authorized 放行它们（G-3 /admission）；好友谓词忽略它们。
-- 严格化后：admission 收紧。
-- 本仓库里写这类边的只有 Connect（connect.rs:683/707）和 ETL，两者都只写 default 边；
-- 但这不足以证明其它部署里没有合法的非 default 或 rules 边（spec §5.1）。
-- 选行用 NOT EXISTS 对照 E，悬空引用不会被漏掉（2026-12-07 修正：原写法
-- LEFT JOIN + NOT(...) 在 profile 不存在时得到 NULL，整行被过滤）。
-- issue 列给出原因；severity = 'integrity_issue' 表示记录损坏，只能走专门修复流程，
-- 管理写入不得把它当正常授权恢复。
-- =========================================================================
SELECT g.env, g.grant_kind, g.id AS edge_id, g.from_id, g.to_id, g.grant_ref_id,
       g.originator_policy_type, g.gmt_create,
       CASE
         WHEN g.grant_kind = 'rules' THEN 'rules_edge'
         WHEN p.id IS NULL THEN 'dangling_profile_ref'
         WHEN p.bot_id <> g.to_id OR p.env <> g.env THEN 'foreign_profile_ref'
         WHEN p.status <> 'active' THEN 'inactive_profile_ref'
         WHEN p.is_default <> 1 THEN 'non_default_profile_ref'
         WHEN g.originator_policy_type <> 'any' THEN 'policy_not_any'
         ELSE 'unclassified'
       END AS issue,
       CASE
         WHEN g.grant_kind = 'permission_profile'
          AND (p.id IS NULL OR p.bot_id <> g.to_id OR p.env <> g.env)
         THEN 'integrity_issue'
         ELSE 'needs_decision'
       END AS severity,
       p.bot_id AS ref_profile_bot, p.env AS ref_profile_env, p.name AS ref_profile_name,
       p.is_default AS ref_is_default, p.status AS ref_profile_status
FROM edge_grants g
LEFT JOIN permission_profiles p
  ON g.grant_kind = 'permission_profile' AND p.id = g.grant_ref_id
WHERE g.status = 'approved'
  AND g.grant_kind IN ('permission_profile', 'rules')
  AND NOT EXISTS (SELECT 1 FROM permission_profiles d
                   WHERE g.grant_kind = 'permission_profile'
                     AND g.originator_policy_type = 'any'
                     AND d.id = g.grant_ref_id
                     AND d.bot_id = g.to_id AND d.env = g.env
                     AND d.is_default = 1 AND d.status = 'active')
ORDER BY severity, g.env, g.grant_kind, g.from_id;

-- =========================================================================
-- DA-5 目标有 approved 的 profile 入边，但没有 active default
-- （ETL 漏了 seed，或 default 被删除）。是 DA-4 的子集，单独列出以便补 seed。
-- =========================================================================
SELECT g.env, g.to_id, COUNT(*) AS inbound_approved_profile_edges
FROM edge_grants g
WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
  AND NOT EXISTS (SELECT 1 FROM permission_profiles p
                   WHERE p.bot_id = g.to_id AND p.env = g.env
                     AND p.is_default = 1 AND p.status = 'active')
GROUP BY g.env, g.to_id
ORDER BY inbound_approved_profile_edges DESC;

-- =========================================================================
-- DA-6 同一 (from, to, env) 有多条 approved 的 permission_profile 边
-- revoke_friend 只撤引用 default 的那条，其余会残留，并继续被 is_authorized 放行。
-- 多条不必然非法（spec §5.1），本段只列出，用途要逐条核实。
-- =========================================================================
SELECT env, from_id, to_id, COUNT(*) AS approved_profile_edges,
       GROUP_CONCAT(grant_ref_id ORDER BY grant_ref_id) AS grant_ref_ids
FROM edge_grants
WHERE status = 'approved' AND grant_kind = 'permission_profile'
GROUP BY env, from_id, to_id
HAVING COUNT(*) > 1
ORDER BY approved_profile_edges DESC;

-- =========================================================================
-- DA-7 端点异常：自环、to 是 Human、端点 bot 已退役或不存在
-- 现状：列表里出现"幽灵好友"，不影响门禁。
-- 2026-12-07 修正：把"已退役"和"不存在"分开。
--   * retired_*：bcs_bots 行还在但 is_deleted = 1。退役只撤 owner/manager 边
--     （edge-permission-store authority/lifecycle.rs:339），profile 边保持 approved；
--     重新激活也只删 owner/manager 边（bcs-bot-store bot_provider_reactivation.rs:115），
--     所以这些边会随重新激活自动恢复生效。按 spec §9.1"退役后只读"，这一类只报告，不撤边。
--   * missing_*：bcs_bots 中没有任何对应行，才是真正的端点缺失。
-- 注意：bcs_bots.env 允许为 NULL；如果该环境的 bot 行 env 为 NULL，需要放宽这里的匹配条件。
-- =========================================================================
SELECT 'self_edge' AS anomaly, g.env, g.id AS edge_id, g.from_id, g.to_id, g.grant_kind
FROM edge_grants g
WHERE g.status = 'approved' AND g.from_id = g.to_id
UNION ALL
SELECT 'human_target', g.env, g.id, g.from_id, g.to_id, g.grant_kind
FROM edge_grants g
WHERE g.status = 'approved' AND g.to_id LIKE 'human\_%'
UNION ALL
SELECT CASE WHEN EXISTS (SELECT 1 FROM bcs_bots b
                          WHERE CAST(b.bot_uuid AS BINARY) = CAST(g.to_id AS BINARY)
                            AND CAST(b.env AS BINARY) = CAST(g.env AS BINARY))
            THEN 'retired_target' ELSE 'missing_target' END,
       g.env, g.id, g.from_id, g.to_id, g.grant_kind
FROM edge_grants g
WHERE g.status = 'approved' AND g.grant_kind IN ('permission_profile', 'rules')
  AND g.to_id NOT LIKE 'human\_%'
  AND NOT EXISTS (SELECT 1 FROM bcs_bots b
                   WHERE CAST(b.bot_uuid AS BINARY) = CAST(g.to_id AS BINARY)
                     AND CAST(b.env AS BINARY) = CAST(g.env AS BINARY)
                     AND COALESCE(b.is_deleted, 0) = 0)
UNION ALL
SELECT CASE WHEN EXISTS (SELECT 1 FROM bcs_bots b
                          WHERE CAST(b.bot_uuid AS BINARY) = CAST(g.from_id AS BINARY)
                            AND CAST(b.env AS BINARY) = CAST(g.env AS BINARY))
            THEN 'retired_source' ELSE 'missing_source' END,
       g.env, g.id, g.from_id, g.to_id, g.grant_kind
FROM edge_grants g
WHERE g.status = 'approved' AND g.grant_kind IN ('permission_profile', 'rules')
  AND g.from_id NOT LIKE 'human\_%'
  AND NOT EXISTS (SELECT 1 FROM bcs_bots b
                   WHERE CAST(b.bot_uuid AS BINARY) = CAST(g.from_id AS BINARY)
                     AND CAST(b.env AS BINARY) = CAST(g.env AS BINARY)
                     AND COALESCE(b.is_deleted, 0) = 0)
ORDER BY anomaly, env;

-- =========================================================================
-- DA-8 Human 关系镜像不一致
-- G-7（旧版 Human DM）读 relation 或旧表，G-5（Human 建群）读边，两条路径结论可能不同。
-- DA-8a：有 E(h→b)，但 relation 缺少任一方向的非 creator 行
-- DA-8b：relation 中 h↔b 双向齐全，但没有 E(h→b)
-- =========================================================================
-- DA-8a
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT x.* FROM (
  SELECT d.env, d.from_id AS human_id, d.to_id AS bot_id,
         EXISTS (SELECT 1 FROM bcs_actor_relations r
                  WHERE r.is_creator = 0
                    AND CAST(r.env AS BINARY) = CAST(d.env AS BINARY)
                    AND CAST(r.from_id AS BINARY) = CAST(d.from_id AS BINARY)
                    AND CAST(r.to_id AS BINARY) = CAST(d.to_id AS BINARY)) AS rel_h_to_b,
         EXISTS (SELECT 1 FROM bcs_actor_relations r
                  WHERE r.is_creator = 0
                    AND CAST(r.env AS BINARY) = CAST(d.env AS BINARY)
                    AND CAST(r.from_id AS BINARY) = CAST(d.to_id AS BINARY)
                    AND CAST(r.to_id AS BINARY) = CAST(d.from_id AS BINARY)) AS rel_b_to_h
  FROM dflt d
  WHERE d.from_id LIKE 'human\_%'
) x
WHERE x.rel_h_to_b = 0 OR x.rel_b_to_h = 0
ORDER BY x.env, x.human_id;

-- DA-8b
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT a.env, a.from_id AS human_id, a.to_id AS bot_id
FROM bcs_actor_relations a
JOIN bcs_actor_relations b
  ON CAST(b.from_id AS BINARY) = CAST(a.to_id AS BINARY)
 AND CAST(b.to_id AS BINARY) = CAST(a.from_id AS BINARY)
 AND CAST(b.env AS BINARY) = CAST(a.env AS BINARY)
 AND b.is_creator = 0
WHERE a.is_creator = 0
  AND a.from_id LIKE 'human\_%' AND a.to_id NOT LIKE 'human\_%'
  AND NOT EXISTS (SELECT 1 FROM dflt d
                   WHERE CAST(d.env AS BINARY) = CAST(a.env AS BINARY)
                     AND CAST(d.from_id AS BINARY) = CAST(a.from_id AS BINARY)
                     AND CAST(d.to_id AS BINARY) = CAST(a.to_id AS BINARY))
ORDER BY a.env, a.from_id;

-- =========================================================================
-- DA-9 bcs_actor_relations 中 Bot↔Bot 双向的非 creator 行，但边上不是好友
-- （订阅边与好友边混在一起）。只记录，目前没有门禁读 Bot 身份的这类数据。
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT a.env, COUNT(*) AS relation_pairs_without_edge_friendship
FROM bcs_actor_relations a
JOIN bcs_actor_relations b
  ON CAST(b.from_id AS BINARY) = CAST(a.to_id AS BINARY)
 AND CAST(b.to_id AS BINARY) = CAST(a.from_id AS BINARY)
 AND CAST(b.env AS BINARY) = CAST(a.env AS BINARY)
 AND b.is_creator = 0
WHERE a.is_creator = 0
  AND a.from_id NOT LIKE 'human\_%' AND a.to_id NOT LIKE 'human\_%'
  AND CAST(a.from_id AS BINARY) < CAST(a.to_id AS BINARY)
  AND NOT (EXISTS (SELECT 1 FROM dflt d
                    WHERE CAST(d.env AS BINARY) = CAST(a.env AS BINARY)
                      AND CAST(d.from_id AS BINARY) = CAST(a.from_id AS BINARY)
                      AND CAST(d.to_id AS BINARY) = CAST(a.to_id AS BINARY))
       AND EXISTS (SELECT 1 FROM dflt d
                    WHERE CAST(d.env AS BINARY) = CAST(a.env AS BINARY)
                      AND CAST(d.from_id AS BINARY) = CAST(a.to_id AS BINARY)
                      AND CAST(d.to_id AS BINARY) = CAST(a.from_id AS BINARY)))
GROUP BY a.env;

-- =========================================================================
-- DA-10 旧表的环境偏差：uk_pair(left_bot, right_bot) 不含 env，
-- 同一对只能出现在一个 env。下面列出：边在 env X 双向齐全，旧表这一对却记在别的 env。
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT a.env AS edge_env, f.env AS legacy_env, a.from_id AS bot_a, a.to_id AS bot_b
FROM dflt a
JOIN dflt b ON b.env = a.env AND b.from_id = a.to_id AND b.to_id = a.from_id
JOIN bcs_friendships f
  ON CAST(f.left_bot AS BINARY) = CAST(a.from_id AS BINARY)
 AND CAST(f.right_bot AS BINARY) = CAST(a.to_id AS BINARY)
WHERE a.from_id NOT LIKE 'human\_%' AND a.to_id NOT LIKE 'human\_%'
  AND CAST(a.from_id AS BINARY) < CAST(a.to_id AS BINARY)
  AND CAST(f.env AS BINARY) <> CAST(a.env AS BINARY)
ORDER BY a.env, a.from_id;

-- =========================================================================
-- DA-11 好友对已经是 Both（Human 为 E(h→b)），但仍有 pending 的 connect 请求（含反向镜像）
-- 不影响门禁，但审批收件箱需要清理。
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
)
SELECT q.env, q.request_id, q.from_id, q.to_id, q.gmt_create
FROM permission_requests q
WHERE q.status = 'pending' AND q.request_kind = 'connect'
  AND (
    (q.from_id LIKE 'human\_%'
      AND EXISTS (SELECT 1 FROM dflt d WHERE d.env = q.env AND d.from_id = q.from_id AND d.to_id = q.to_id))
    OR
    (q.from_id NOT LIKE 'human\_%' AND q.to_id NOT LIKE 'human\_%'
      AND EXISTS (SELECT 1 FROM dflt d WHERE d.env = q.env AND d.from_id = q.from_id AND d.to_id = q.to_id)
      AND EXISTS (SELECT 1 FROM dflt d WHERE d.env = q.env AND d.from_id = q.to_id AND d.to_id = q.from_id))
  )
ORDER BY q.env, q.gmt_create;

-- =========================================================================
-- DA-12 存量群对照 spec §4.3 的新约束（只报告，不追溯）
-- 中心成员 lead：chat 和 state_machine 群取 driver_bot；manager_worker 群取 role='manager' 的参与者。
-- 输出每个 bot 成员的两个方向是否有边，以及双方的可见性。
-- 同主放行（collaboration_owner）无法用 SQL 计算，所以结果是上界，最终以应用侧影子比对为准。
-- state_machine 群按方案 S-A 应该只检查 assignee；这里近似为全部 bot 成员（上界）。
-- 群状态过滤（record_status / lifecycle_status = 'active'）按实际取值调整。
-- =========================================================================
WITH dflt AS (
  SELECT g.id, g.env, g.from_id, g.to_id
  FROM edge_grants g
  JOIN permission_profiles p
    ON p.id = g.grant_ref_id AND p.bot_id = g.to_id AND p.env = g.env
   AND p.is_default = 1 AND p.status = 'active'
  WHERE g.status = 'approved' AND g.grant_kind = 'permission_profile'
    AND g.originator_policy_type = 'any'
),
grp AS (
  SELECT gr.group_id, gr.env, gr.group_strategy,
         CASE WHEN gr.group_strategy = 'manager_worker'
              THEN (SELECT MIN(m.bot_uuid) FROM bcs_group_participants m
                     WHERE m.group_id = gr.group_id
                       AND CAST(m.env AS BINARY) = CAST(gr.env AS BINARY)
                       AND m.role = 'manager')
              ELSE gr.driver_bot END AS lead_bot
  FROM bcs_groups gr
  WHERE gr.record_status = 'active' AND gr.lifecycle_status = 'active'
),
edges AS (
  SELECT grp.group_strategy, grp.group_id, grp.env, grp.lead_bot,
         gp.bot_uuid AS member_bot, gp.role,
         EXISTS (SELECT 1 FROM dflt d
                  WHERE CAST(d.env AS BINARY) = CAST(grp.env AS BINARY)
                    AND CAST(d.from_id AS BINARY) = CAST(grp.lead_bot AS BINARY)
                    AND CAST(d.to_id AS BINARY) = CAST(gp.bot_uuid AS BINARY)) AS lead_to_member,
         EXISTS (SELECT 1 FROM dflt d
                  WHERE CAST(d.env AS BINARY) = CAST(grp.env AS BINARY)
                    AND CAST(d.from_id AS BINARY) = CAST(gp.bot_uuid AS BINARY)
                    AND CAST(d.to_id AS BINARY) = CAST(grp.lead_bot AS BINARY)) AS member_to_lead,
         (SELECT b.visibility FROM bcs_bots b
           WHERE CAST(b.bot_uuid AS BINARY) = CAST(gp.bot_uuid AS BINARY)
             AND CAST(b.env AS BINARY) = CAST(grp.env AS BINARY) LIMIT 1) AS member_visibility,
         (SELECT b.visibility FROM bcs_bots b
           WHERE CAST(b.bot_uuid AS BINARY) = CAST(grp.lead_bot AS BINARY)
             AND CAST(b.env AS BINARY) = CAST(grp.env AS BINARY) LIMIT 1) AS lead_visibility
  FROM grp
  JOIN bcs_group_participants gp
    ON gp.group_id = grp.group_id AND CAST(gp.env AS BINARY) = CAST(grp.env AS BINARY)
  WHERE gp.bot_uuid NOT LIKE 'human\_%'
    AND CAST(gp.bot_uuid AS BINARY) <> CAST(grp.lead_bot AS BINARY)
)
SELECT *
FROM edges
WHERE (group_strategy = 'chat'
        AND ((lead_to_member = 0 AND COALESCE(member_visibility, '') <> 'public')
          OR (member_to_lead = 0 AND COALESCE(lead_visibility, '') <> 'public')))
   OR (group_strategy = 'manager_worker' AND role = 'worker'
        AND lead_to_member = 0 AND COALESCE(member_visibility, '') <> 'public')
   OR (group_strategy = 'state_machine'
        AND lead_to_member = 0 AND COALESCE(member_visibility, '') <> 'public')
ORDER BY group_strategy, env, group_id;
