import { BlockList, isIP } from 'node:net';
import type { RequestHandler } from 'express';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import type { ClawWebMachineEnvironment } from './environment.js';

const loopback = new BlockList();
loopback.addSubnet('127.0.0.0', 8, 'ipv4');
loopback.addAddress('::1', 'ipv6');

function isSocketLoopback(address: string | undefined): boolean {
  if (!address) return false;
  const version = isIP(address);
  return version !== 0 && loopback.check(address, version === 4 ? 'ipv4' : 'ipv6');
}

/** Existing policy for explicitly mounted public engine APIs: only dev with
 * no configured key can use socket-loopback instead of a signature.
 */
export function createInternalEngineAuth(config: {
  environment: ClawWebMachineEnvironment;
  publicKeyB64: string;
}): RequestHandler {
  if (config.publicKeyB64 !== '' || config.environment !== 'dev') {
    return createRequiredInternalEngineSignature(config.publicKeyB64);
  }
  return (req, res, next) => {
    res.setHeader('Cache-Control', 'private, no-store');
    if (!isSocketLoopback(req.socket.remoteAddress)) {
      res.status(403).json({ success: false, error: 'Forbidden', message: 'Unsigned engine requests require a dev loopback socket' });
      return;
    }
    next();
  };
}
