import { createPluginRuntimeStore } from 'openclaw/plugin-sdk/runtime-store';
import type { PluginRuntime } from './api.js';
import { withBcsTurnWindow } from './turn-window.js';

const { setRuntime: storeBcsRuntime, getRuntime: getBcsRuntime } =
    createPluginRuntimeStore<PluginRuntime>(
      'BCS runtime not initialized - plugin not registered',
    );
function setBcsRuntime(runtime: PluginRuntime): void {
  storeBcsRuntime(withBcsTurnWindow(runtime));
}
export { getBcsRuntime, setBcsRuntime };
