import { createPublicKey, verify, type KeyObject } from 'node:crypto';
import type { RequestHandler, Response } from 'express';

const MAX_CLOCK_SKEW_MS = 5 * 60 * 1000;

function base64(value: string): Buffer {
  const decoded = Buffer.from(value, 'base64');
  // Buffer's base64 decoder otherwise tolerates junk, whitespace and missing padding.
  if (!value || decoded.toString('base64') !== value) throw new Error('Invalid base64');
  return decoded;
}
function deny(res: Response, status: 401 | 503): void {
  const error = status === 503 ? 'Service Unavailable' : 'Unauthorized';
  const message = status === 503 ? 'Engine signature verification is not configured correctly' : 'Valid engine signature required';
  res.status(status).json({ success: false, error, message });
}

/** Required engine authentication, mounted after JSON parsing. Ed25519 signs
 * `${timestamp}.${JSON.stringify(body)}` (empty body for GET/DELETE/HEAD).
 * The five-minute window is symmetric; this existing wire format does not bind
 * the method/path or provide one-time nonces. Use a trusted transport.
 */
export function createRequiredInternalEngineSignature(publicKeyB64: string): RequestHandler {
  let publicKey: KeyObject;
  try {
    publicKey = createPublicKey({ key: base64(publicKeyB64), format: 'der', type: 'spki' });
    if (publicKey.asymmetricKeyType !== 'ed25519') throw new Error('Ed25519 required');
  } catch {
    // A malformed configured key must never activate the unsigned dev fallback.
    return (_req, res) => { res.setHeader('Cache-Control', 'private, no-store'); deny(res, 503); };
  }

  return (req, res, next) => {
    res.setHeader('Cache-Control', 'private, no-store');
    const timestamp = req.headers['x-timestamp'];
    const signature = req.headers['x-signature'];
    if (typeof timestamp !== 'string' || !/^[1-9]\d{0,15}$/.test(timestamp) || typeof signature !== 'string') {
      deny(res, 401); return;
    }
    const time = Number(timestamp);
    if (!Number.isSafeInteger(time) || Math.abs(Date.now() - time) > MAX_CLOCK_SKEW_MS) { deny(res, 401); return; }
    try {
      const bodyFree = req.method === 'GET' || req.method === 'DELETE' || req.method === 'HEAD';
      const hasPayload = req.headers['transfer-encoding'] !== undefined || Number(req.headers['content-length'] ?? 0) > 0;
      // Reject unsigned payloads rather than authenticate an empty string and pass a body on.
      if ((bodyFree && (req.body !== undefined || hasPayload)) || (hasPayload && req.body === undefined)) {
        deny(res, 401); return;
      }
      const bodyJSON = bodyFree || req.body === undefined ? '' : JSON.stringify(req.body);
      const bytes = base64(signature);
      if (bytes.length !== 64 || !verify(null, Buffer.from(`${timestamp}.${bodyJSON}`), publicKey, bytes)) {
        deny(res, 401); return;
      }
    } catch { deny(res, 401); return; }
    next();
  };
}
