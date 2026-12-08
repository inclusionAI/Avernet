"""Operator-only scorecard for an explicitly published, single-seed binary benchmark.

The catalog is supplied by the trusted profile, never inferred from private rollouts.
Only fully graded pairs count. In particular, a missing pair is not a failed check.
"""

from dataclasses import asdict, dataclass, replace


@dataclass(frozen=True)
class BenchmarkItem:
    case_id: str
    split: str
    instruction: str
    candidate: float | None = None
    parent: float | None = None


@dataclass(frozen=True)
class BenchmarkReport:
    benchmark: str
    grader: str
    items: tuple[BenchmarkItem, ...]

    def with_pairs(self, pairs: dict[str, tuple[float, float]]) -> "BenchmarkReport":
        return replace(
            self,
            items=tuple(
                replace(row, candidate=pairs[row.case_id][0], parent=pairs[row.case_id][1])
                if row.case_id in pairs
                else row
                for row in self.items
            ),
        )

    def public_summary(self) -> dict:
        scored = [row for row in self.items if row.candidate is not None and row.parent is not None]
        complete = bool(scored) and len(scored) == len(self.items)
        return {
            **asdict(self),
            "completed": len(scored),
            "total": len(self.items),
            "candidate_points": sum(row.candidate for row in scored) if complete else None,
            "parent_points": sum(row.parent for row in scored) if complete else None,
        }
