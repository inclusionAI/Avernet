import type { RsiCandidateReport } from '@/services/rsi/service';

const rules: Record<string, string> = {
  'punctuation:no_comma': '回答中不能有英文逗号',
  'startend:quotation': '回答首尾必须是英文双引号',
};
const totalScore = (points: number | null, total: number) =>
  points === null || total === 0 ? '暂无总分' : `${points}/${total}（${Number(((100 * points) / total).toFixed(1))}%）`;
const earned = (score: number | null) => score === null ? '未获配对分数' : `${score} · ${score === 1 ? '通过' : '未通过'}`;

export function RsiBenchmarkScorecard({ report }: { report: RsiCandidateReport }) {
  const scores = report.benchmark_report;
  if (!scores) {
    if (report.verification_profile !== 'eval-only/ifeval-persona@1') return null;
    return <p>{report.verdict === 'pending' ? '评测中，尚无最终评分报告。' : '本次运行没有留存逐题评分，无法还原总分。'}</p>;
  }
  return (
    <section aria-label="公开 benchmark 评分报告" className="my-2 space-y-1 rounded-md border border-input p-2">
      <h6 className="font-medium">公开 benchmark 评分报告 · {scores.benchmark}</h6>
      <p>候选总分：{totalScore(scores.candidate_points, scores.total)}；父版本总分：{totalScore(scores.parent_points, scores.total)}</p>
      <p className="text-muted-foreground">已配对评分 {scores.completed}/{scores.total} 题 · {scores.grader}。每题 1 分，只检查指令遵循；安全检查不计入总分。这是公开题子集，不是全量榜单分数。</p>
      {scores.completed < scores.total && <p>评分未完成；未取得配对结果的题不按 0 分计，也不折算总分。</p>}
      <div className="overflow-x-auto">
        <table aria-label="逐题评分" className="w-full text-left text-xs">
          <thead><tr><th>题号 / 分片</th><th>评分规则</th><th>父版本</th><th>候选</th></tr></thead>
          <tbody>{scores.items.map((row) => (
            <tr key={row.case_id} className="border-t border-input">
              <th scope="row" className="pr-2 font-normal">{row.case_id} · {row.split}</th>
              <td className="pr-2">{rules[row.instruction] ?? row.instruction}</td><td>{earned(row.parent)}</td><td>{earned(row.candidate)}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  );
}
