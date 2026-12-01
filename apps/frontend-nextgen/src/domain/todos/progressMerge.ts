import type { TodoProgress, TodoStageProgress } from './models';

function preserveLoadedDetails(previous: TodoStageProgress, incoming: TodoStageProgress): TodoStageProgress {
  if (incoming.detailsLoaded || !previous.detailsLoaded) return incoming;
  if (incoming.stageRolloutId === undefined || previous.stageRolloutId !== incoming.stageRolloutId) {
    return incoming;
  }

  return {
    ...incoming,
    summary: previous.summary,
    currentStep: previous.currentStep,
    steps: previous.steps,
    detailsLoaded: true,
    messagesComplete: previous.messagesComplete,
    ignoredMessageCount: previous.ignoredMessageCount,
    updatedAt: previous.updatedAt,
  };
}

/**
 * Progress responses load details for one stage at a time. Keep already-loaded
 * details from the same stage rollout while accepting fresh status/output data.
 */
export function mergeTodoProgressDetails(previous: TodoProgress | null, incoming: TodoProgress): TodoProgress {
  if (!previous || previous.todoId !== incoming.todoId) return incoming;

  const previousByCode = new Map(previous.stages.map((stage) => [stage.code, stage]));
  return {
    ...incoming,
    stages: incoming.stages.map((stage) => {
      const previousStage = previousByCode.get(stage.code);
      return previousStage ? preserveLoadedDetails(previousStage, stage) : stage;
    }),
  };
}
