import { useEffect, useState } from "react";
import { insightApi } from "../../api/insight";
import type { ImprovementDetail } from "../../types/insight";

type Bot = Awaited<ReturnType<typeof insightApi.repairBots>>["bots"][number];
export type RepairTarget = { botId: string; botEnv?: string; crossBotConfirmed: boolean };

function botKey(bot: Bot) {
  return bot.env ? JSON.stringify([bot.botId, bot.env]) : bot.botId;
}

export function RepairTargetPicker({ item, ownerId, sourceOnly = false, onChange }: {
  item: ImprovementDetail;
  ownerId: string;
  sourceOnly?: boolean;
  onChange: (selection: RepairTarget | null) => void;
}) {
  const [bots, setBots] = useState<Bot[]>([]);
  const [key, setKey] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const { botId, botOwnerUserId } = item;

  useEffect(() => {
    let active = true;
    if (!ownerId) return;
    insightApi.repairBots(ownerId).then(result => {
      if (!active) return;
      const available = result.bots.filter(bot =>
        bot.botType?.toLowerCase() !== "service" && bot.accessType !== "collaborator"
        && (!bot.ownerId || bot.ownerId === ownerId)
        && (!bot.activeEngine || bot.activeEngine.toLowerCase() === "openclaw")
        && (!sourceOnly || (botOwnerUserId === ownerId && bot.botId === botId)));
      const source = available.filter(bot => botOwnerUserId === ownerId && bot.botId === botId);
      setBots(available);
      setKey(source.length === 1 ? botKey(source[0]) : "");
      setConfirmed(false);
    }).catch(reason => {
      if (active) setError(reason instanceof Error ? reason.message : "测试 Bot 列表加载失败");
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [ownerId, botId, botOwnerUserId, sourceOnly]);

  const selected = bots.find(bot => botKey(bot) === key);
  const crossBot = Boolean(selected && (botOwnerUserId !== ownerId || botId !== selected.botId));
  useEffect(() => {
    onChange(selected && (!crossBot || confirmed)
      ? { botId: selected.botId, botEnv: selected.env || undefined, crossBotConfirmed: crossBot }
      : null);
  }, [selected, crossBot, confirmed, onChange]);

  return <section>
    <p className="text-xs font-semibold text-gray-700">测试 Bot</p>
    <select aria-label="测试 Bot" className="mt-2 w-full rounded-xl border border-gray-200 bg-white px-3 py-2.5 text-sm"
      value={key} disabled={loading} onChange={event => { setKey(event.target.value); setConfirmed(false); }}>
      <option value="">{loading ? "正在加载测试 Bot…" : "请选择测试 Bot"}</option>
      {bots.map(bot => <option key={botKey(bot)} value={botKey(bot)}>
        {bot.botName || bot.botId} · {bot.botId}{bot.env && ` · ${bot.env}`}
      </option>)}
    </select>
    {!ownerId && <p role="alert">无法识别当前用户，请重新登录。</p>}
    {error && <p role="alert" className="mt-2 text-xs text-red-700">{error}</p>}
    {!loading && bots.length === 0 && !error && <p className="mt-2 text-xs text-amber-700">暂无可用于修复的测试 Bot。</p>}
    {selected && <p className="mt-2 text-xs text-gray-500">执行目标　{ownerId} / {selected.botId} {selected.env}</p>}
    {crossBot && <label className="mt-3 flex items-start gap-2 rounded-lg bg-amber-50 p-3 text-xs leading-5 text-amber-900">
      <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
      确认跨 Bot 修复。失败证据来自 {botOwnerUserId} / {botId}，只将脱敏摘要用于所选测试 Bot。
    </label>}
  </section>;
}
