import type { ClawevolveModuleOptions } from '@avernet/clawevolve';
import { resolveAuthMeIdentity } from './auth-me.js';
import type { ClawWebStartContext } from './bootstrap.js';

/** Deliberate opt-in for a local demo only. Remote hosts must supply their own verified admin resolver. */
export function localCompressionHost(context: ClawWebStartContext, origin?: string): ClawevolveModuleOptions['compressionLaunch'] {
  if (!origin) return undefined;
  const url = new URL(origin);
  if (context.environment !== 'dev' || context.profile !== 'public' || origin !== url.origin
    || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) || url.protocol !== 'http:') {
    throw new Error('TRACECOMP_DEV_ORIGIN requires an exact loopback HTTP origin and the public dev profile');
  }
  return {
    origin,
    async resolveAdmin(request) {
      if (request.get('host') !== url.host || request.get('forwarded') || request.get('x-forwarded-for')) return null;
      const identity = resolveAuthMeIdentity(request, { environment: context.environment });
      return identity?.userId === 'dev_local' ? identity.userId : null;
    },
  };
}
