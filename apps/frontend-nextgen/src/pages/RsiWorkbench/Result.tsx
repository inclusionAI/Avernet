import { CheckCircle2, FileText, Trophy } from 'lucide-react';
import type { Task } from './api';
import { Json, points, Status, when } from './common';

interface Patch {
  ops: { target: string; edits?: { diff?: string }[] }[];
}
interface Case {
  case_id: string;
  status?: string;
  baseline?: boolean | null;
  candidate?: boolean | null;
  change?: string;
  baseline_grade?: { score?: number };
  candidate_grade?: { score?: number };
  error_code?: string;
}
export interface EvidenceData {
  diff?: string;
  patches?: { repo: string; diff: string }[];
  documents?: string[];
  genome_patch?: Patch;
  items?: Case[];
}

export function BotResult({ task }: { task: Task }) {
  const best = task.best_candidate;
  const decision = task.delivery_decision;
  const base = decision?.baseline;
  const receipt = task.delivery;
  const delivered = task.delivery_status === 'draft' && receipt?.status === 'draft';
  const gain = base && best ? best.passed - base.passed : undefined;
  const meanGain = typeof base?.judge_mean === 'number' && typeof best?.judge_mean === 'number' ? best.judge_mean - base.judge_mean : undefined;
  // Older control planes embedded a pre-delivery instruction in the decision text.
  const explanation = decision?.explanation?.replace(
    /满足草稿交付条件，仍需核验权限和草稿状态。|未开启自动交付，需手动审核。/g,
    '',
  );
  return (
    <>
      {best && (
        <div className="rs-result">
          <div>
            <small>
              <Trophy />
              {task.selection_final ? '最优候选' : '当前最佳'}
            </small>
            <strong>第 {best.round} 轮</strong>
          </div>
          <div>
            <small>通过题数</small>
            <strong>{points(best)}</strong>
            {typeof gain === 'number' && (
              <span>
                较统一基线 {gain > 0 ? '+' : ''}
                {gain} 题
              </span>
            )}
          </div>
          {typeof best.judge_mean === 'number' && (
            <div>
              <small>评审均分</small>
              <strong>{best.judge_mean.toFixed(2)}</strong>
              {typeof meanGain === 'number' && (
                <span>
                  较统一基线 {meanGain > 0 ? '+' : ''}
                  {meanGain.toFixed(2)}
                </span>
              )}
            </div>
          )}
          {delivered && typeof receipt.draft_version === 'number' && (
            <div>
              <small>交付版本</small>
              <strong>v{receipt.draft_version} 草稿</strong>
            </div>
          )}
        </div>
      )}
      {explanation && <p>{explanation}</p>}
      {delivered && (
        <div className="rs-receipt">
          <CheckCircle2 />
          <span>
            {task.review_status === 'approve' &&
              (task.auto_draft?.status === 'submitted' ? '自动审核通过，' : '审核通过，')}
            {receipt.editor_verified ? '草稿已写入并核验' : '已交付草稿'}。
            {typeof receipt.version === 'number' && <>正式版仍为 v{receipt.version}。</>}发布需人工确认。
          </span>
          {receipt.at && <small>{when(receipt.at)}</small>}
        </div>
      )}
    </>
  );
}

export function PatchView({ patch }: { patch: Patch }) {
  return (
    <>
      {patch.ops.map((op, index) => (
        <div className="rs-patch" key={index}>
          <b>
            <FileText />
            {op.target}
          </b>
          {op.edits?.length && op.edits.every((edit) => typeof edit.diff === 'string') ? (
            op.edits.map(({ diff }, i) => (
              <pre key={i}>
                {diff
                  ?.trimEnd()
                  .split('\n')
                  .map((line, j) => (
                    <span data-prefix={line[0]} key={j}>
                      {line}
                      {'\n'}
                    </span>
                  ))}
              </pre>
            ))
          ) : (
            <Json value={op} />
          )}
        </div>
      ))}
      <details>
        <summary>查看完整补丁</summary>
        <Json value={patch} />
      </details>
    </>
  );
}

export function CaseTable({ items }: { items: Case[] }) {
  const paired = items.some((c) => c.baseline !== undefined);
  function grade(passed?: boolean | null, score?: number) {
    if (typeof passed !== 'boolean') return '—';
    return (passed ? '通过' : '未通过') + (typeof score === 'number' ? ' · ' + score + ' 分' : '');
  }
  return (
    <>
      <div className="rs-scroll">
        <table>
          <thead>
            <tr>
              <th>题目</th>
              {paired && <th>当轮基线</th>}
              <th>候选</th>
              <th>{paired ? '通过状态变化' : '结果'}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => (
              <tr key={c.case_id}>
                <td>{c.case_id}</td>
                {paired && <td>{grade(c.baseline, c.baseline_grade?.score)}</td>}
                <td>{grade(c.candidate, c.candidate_grade?.score)}</td>
                <td>{c.error_code || (c.status && c.status !== 'completed' ? <Status value={c.status} /> : c.change ? <Status value={c.change} /> : '—')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary>查看评分详情</summary>
        <Json value={items} />
      </details>
    </>
  );
}
