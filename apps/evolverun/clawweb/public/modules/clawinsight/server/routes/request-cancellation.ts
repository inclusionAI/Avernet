import type { Request, Response } from 'express';

/** Response close signals client disconnect; request close also fires after a normal parsed body. */
export async function withRequestCancellation<T>(req: Request, res: Response,
  run: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  const cancel = () => { if (!res.writableEnded) controller.abort(); };
  res.once('close', cancel);
  if (req.aborted || res.destroyed) controller.abort();
  try { return await run(controller.signal); }
  finally { res.off('close', cancel); }
}
