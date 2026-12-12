import { Badge } from '@/components/ui/Badge';
import { recoveryConclusion } from '@/domain/recovery/presentation';

export function RecoveryConclusion({ value }: { value?: string | null }) {
  const conclusion = recoveryConclusion(value);
  return (
    <Badge tone={conclusion.tone} className="whitespace-nowrap">
      {conclusion.label}
    </Badge>
  );
}
