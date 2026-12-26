// Package runtime owns BCN run lifetimes. One Runtime serves one socket.
package runtime

import (
	"context"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/protocol"
	"strings"
	"sync"
	"time"
)

type Player interface {
	Answer(context.Context, *domain.Task) (string, error)
}
type Frame map[string]any
type Sender func(Frame) error
type run struct {
	id, session        string
	owner              *Runtime
	cancel             context.CancelFunc
	done               chan struct{}
	confirmed          chan struct{}
	terminal, aborting bool
}
type Memory struct {
	mu        sync.Mutex
	runs      map[string]*run
	private   map[string]domain.Private
	completed []string
	limit     int
}

func NewMemory() *Memory {
	return &Memory{runs: make(map[string]*run), private: make(map[string]domain.Private), limit: 1024}
}

type Runtime struct {
	ctx       context.Context
	cancel    context.CancelFunc
	player    Player
	send      Sender
	mem       *Memory
	budget    time.Duration
	abortWait time.Duration
}

func New(ctx context.Context, p Player, send Sender, m *Memory, budget time.Duration) *Runtime {
	ctx, cancel := context.WithCancel(ctx)
	return &Runtime{ctx: ctx, cancel: cancel, player: p, send: send, mem: m, budget: budget, abortWait: 2 * time.Second}
}
func (r *Runtime) Done() <-chan struct{} { return r.ctx.Done() }
func (r *Runtime) Close() {
	r.cancel()
	r.mem.mu.Lock()
	defer r.mem.mu.Unlock()
	for _, v := range r.mem.runs {
		if v.owner == r {
			r.complete(v)
		}
	}
}
func (r *Runtime) write(f Frame) {
	if r.ctx.Err() == nil && r.send(f) != nil {
		r.Close()
	}
}
func (r *Runtime) reply(id string, p Frame) {
	r.write(Frame{"type": "res", "id": id, "ok": true, "payload": p})
}
func (r *Runtime) Reject(id, code string) {
	r.write(Frame{"type": "res", "id": id, "ok": false, "error": Frame{"code": code, "message": "Rejected player request", "retryable": false}})
}

// Dispatch 由连接的单个读循环调用，写 ACK 时不持有状态锁。
func (r *Runtime) Dispatch(f *protocol.Frame) {
	if f.Type != "req" || r.ctx.Err() != nil {
		return
	}
	p := &f.Params
	if strings.TrimSpace(f.ID) == "" || strings.TrimSpace(p.Session) == "" {
		r.Reject(f.ID, "invalid_request")
		return
	}
	if f.Method == "chat.abort" && (p.Canonical == "" || p.Canonical == p.Session) {
		r.abort(f.ID, p.Session, p.RunID)
		return
	}
	if f.Method == "chat.history" && (p.Canonical == "" || p.Canonical == p.Session) {
		r.reply(f.ID, Frame{"session_key": p.Session, "session_id": p.Session, "messages": []any{}})
		return
	}
	if f.Method == "chat.inject" && p.Canonical == p.Session {
		// 群广播仅确认接收，不进入决策上下文。
		r.reply(f.ID, Frame{})
		return
	}
	if f.Method != "chat.send" || p.Canonical != p.Session {
		r.Reject(f.ID, "invalid_request")
		return
	}
	r.start(f)
}
func (r *Runtime) start(f *protocol.Frame) {
	id, s := f.ID, f.Params.Session
	budget := r.budget
	if ms := f.Params.Timeout; ms != nil {
		if *ms <= 0 {
			r.Reject(id, "invalid_request")
			return
		}
		// 先比较毫秒数，避免不受信任的大数在转换时溢出。
		if *ms <= budget.Milliseconds() {
			budget = time.Duration(*ms) * time.Millisecond
		}
	}
	m := r.mem
	m.mu.Lock()
	if v := m.runs[id]; v != nil {
		m.mu.Unlock()
		if v.session != s {
			r.Reject(id, "invalid_request")
		} else {
			r.reply(id, Frame{"run_id": id})
		}
		return
	}
	previous := m.private[s]
	m.mu.Unlock()
	text, err := f.Text()
	if err != nil {
		r.Reject(id, "invalid_request")
		return
	}
	task, err := protocol.Parse(text, previous)
	if err != nil {
		r.Reject(id, "invalid_request")
		return
	}
	m.mu.Lock()
	if task.Word != "" && ((previous.Word != "" && previous != task.Private) || (previous.Word == "" && len(m.private) >= m.limit)) {
		m.mu.Unlock()
		r.Reject(id, "invalid_request")
		return
	}
	if len(m.runs) >= m.limit {
		// 仅回收完成记录，活动任务不能被挤掉。
		if len(m.completed) == 0 {
			m.mu.Unlock()
			r.Reject(id, "unavailable")
			return
		}
		delete(m.runs, m.completed[0])
		m.completed = m.completed[1:]
	}
	if task.Word != "" {
		m.private[s] = task.Private
	}
	if r.ctx.Err() != nil {
		m.mu.Unlock()
		return
	}
	ctx, cancel := context.WithTimeout(r.ctx, budget)
	v := &run{id: id, session: s, owner: r, cancel: cancel, done: make(chan struct{})}
	m.runs[id] = v
	m.mu.Unlock()
	r.reply(id, Frame{"run_id": id})
	if r.ctx.Err() != nil {
		cancel()
		return
	}
	// 即使模型忽略取消，截止时间也能独立交付 error。
	stop := context.AfterFunc(ctx, func() { r.finish(v, ctx, "", ctx.Err()) })
	go func() {
		defer stop()
		if ctx.Err() != nil {
			close(v.done)
			r.finish(v, ctx, "", ctx.Err())
			return
		}
		out, err := r.player.Answer(ctx, task)
		close(v.done)
		r.finish(v, ctx, out, err)
	}()
}

// 持锁提交唯一终态，释放连接引用，保留去重所需的标识。
func (r *Runtime) complete(v *run) {
	v.terminal = true
	v.owner = nil
	v.cancel = nil
	r.mem.completed = append(r.mem.completed, v.id)
}
func (r *Runtime) finish(v *run, ctx context.Context, out string, err error) {
	r.mem.mu.Lock()
	if v.terminal || v.aborting || r.ctx.Err() != nil {
		r.mem.mu.Unlock()
		return
	}
	cancel := v.cancel
	deadline, _ := ctx.Deadline()
	expired := ctx.Err() != nil || !time.Now().Before(deadline)
	r.complete(v)
	r.mem.mu.Unlock()
	defer cancel()
	if err != nil || out == "" || expired {
		r.emit(v, Frame{"state": "error", "errorCode": "PLAYER_EXECUTION_FAILED", "errorMessage": "Player task failed"})
		return
	}
	r.emit(v, Frame{"state": "final", "content": out, "stopReason": "complete"})
}
func (r *Runtime) emit(v *run, p Frame) {
	// 不发送 delta，唯一终态是本运行的第一个事件。
	p["runId"], p["sessionId"], p["seq"], p["ts"] = v.id, v.session, 1, time.Now().UnixMilli()
	r.write(Frame{"type": "event", "event": "chat", "seq": 1, "payload": p})
}
