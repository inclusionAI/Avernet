/** Public session path transport; ordinary IDs and all authorization parameters stay unchanged. */
const needsEncoding = (id: string) => /[/?#%\\]/.test(id) || id === '.' || id === '..';
export function sessionIdPath(sessionId: string): string {
  if (!needsEncoding(sessionId)) return sessionId;
  const bytes = new TextEncoder().encode(sessionId);
  let binary = '';
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function sessionIdParams<T extends object>(sessionId: string, params: T): T & { session_id_encoding?: 'base64url' } {
  return needsEncoding(sessionId) ? { ...params, session_id_encoding: 'base64url' } : params;
}
