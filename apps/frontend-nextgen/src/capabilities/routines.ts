import type { BotEditorModel } from '@/domain/botEditor';
import type { ManagedRoutine, RoutineContext, RoutineForm } from '@/services/botScheduledTasks/types';
import type { ReactNode } from 'react';

/** Optional content-only extension. Host retains identity, authorization and targets. */
export interface RoutineExtension {
  initialize: (form: RoutineForm, editing: boolean) => RoutineForm;
  serialize: (form: RoutineForm) => Pick<RoutineForm, 'command' | 'runtime' | 'engine_properties'>;
  /** Optional task configuration displayed before the shared schedule controls. */
  renderConfiguration?: (props: RoutineExtensionProps) => ReactNode;
  renderFields: (props: RoutineExtensionProps) => ReactNode;
  renderModel?: (
    props: RoutineExtensionProps & {
      models: BotEditorModel[];
      loading: boolean;
      error: string;
      /** Optional host catalog UI; extensions keep their runtime filtering, the host keeps selection wiring. */
      renderCatalog?: (options: BotEditorModel[]) => ReactNode;
    },
  ) => ReactNode;
  detailFields?: (task: ManagedRoutine) => Array<[string, ReactNode]>;
  readableCommand?: (task: ManagedRoutine) => string;
  isVisible?: (task: ManagedRoutine) => boolean;
}
export interface RoutineExtensionProps {
  form: RoutineForm;
  editing: boolean;
  disabled: boolean;
  onChange: (form: RoutineForm) => void;
}
export type ResolveRoutineExtension = (context: RoutineContext) => RoutineExtension | undefined;
