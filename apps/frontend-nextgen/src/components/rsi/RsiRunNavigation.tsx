/** Bot-scoped Run selection. */
import { Button } from '@/components/ui/Button';
import type { RsiRun } from '@/services/rsi/service';

export function RsiRunList({
  runs,
  selectedId,
  onSelect,
}: {
  runs: RsiRun[];
  selectedId: string;
  onSelect: (runId: string) => void;
}) {
  return (
    <>
      {runs.map((run) => (
        <Button
          key={run.id}
          variant="outline"
          onClick={() => onSelect(run.id)}
          className={`h-auto w-full flex-col items-start gap-0 whitespace-normal rounded-md p-2 text-left text-xs ${
            run.id === selectedId ? 'border-primary bg-primary/10' : 'border-input'
          }`}
        >
          <span className="block">
            {run.id} · {run.status} · attempt {run.attempt}
          </span>
          <span className="text-muted-foreground">
            {run.binding_id} · candidate {run.candidate_count}
          </span>
        </Button>
      ))}
    </>
  );
}
