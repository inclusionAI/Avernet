import type { RecoveryStoredTask } from "../session-recovery/task-contracts.js";
import { ticketView } from "./ticket.js";

/** Snapshots outlive the sender via GET. Never dispatch work from a delivery retry. */
export class TicketDelivery {
  private readonly timers = new Set<ReturnType<typeof setTimeout>>();
  private disposed = false;
  constructor(private readonly publicBaseUrl: string,
    private readonly deliver: (caller: string, result: ReturnType<typeof ticketView>) => Promise<void>) {}

  send(task: RecoveryStoredTask) {
    const ticket = task.request.ticket;
    if (!ticket || this.disposed) return;
    const payload = ticketView(task, this.publicBaseUrl);
    const attempt = async (index: number) => {
      if (this.disposed) return;
      try { await this.deliver(ticket.caller, payload); }
      catch {
        const delay = [60000, 300000, 900000][index];
        console.warn("[repair-v2] callback failed", { taskId: task.taskId, version: task.version, attempt: index + 1 });
        if (!delay || this.disposed) return;
        const timer = setTimeout(() => { this.timers.delete(timer); void attempt(index + 1); }, delay);
        this.timers.add(timer);
        timer.unref();
      }
    };
    void attempt(0);
  }

  dispose() {
    this.disposed = true;
    for (const timer of this.timers) clearTimeout(timer);
    this.timers.clear();
  }
}
