package transport

import (
	"context"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
)

type delayed struct{ started, release, returned chan struct{} }

func (p *delayed) Answer(ctx context.Context, d *domain.Task) (string, error) {
	if d.Kind == domain.Eulogy {
		if d.Word == "雨伞" {
			return "怀疑3号「很宽」", nil
		}
		return "missing", nil
	}
	close(p.started)
	<-p.release
	close(p.returned)
	return "stale", nil
}
func TestReconnect(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	p := &delayed{make(chan struct{}), make(chan struct{}), make(chan struct{})}
	var count atomic.Int32
	var final atomic.Bool
	cfg := mockBCS(t, true, func(ctx context.Context, c *websocket.Conn, params packet) {
		n := count.Add(1)
		if n > 1 && params["token"] != "test-only" {
			t.Error("identity changed")
			return
		}
		if n == 2 {
			wsjson.Write(ctx, c, packet{"type": "res", "id": "connect", "ok": false, "error": packet{"code": "already_connected"}})
			return
		}
		if n > 3 {
			t.Error("unexpected reconnect")
			return
		}
		wsjson.Write(ctx, c, handshake())
		text := "[State Machine Task]\nnode_id: speak_2\n\n[Input]\n{}\n\n[Upstream Outputs]\n(none)\n\n[Instruction]\n你是2号，你的词是【雨伞】。第1轮发言。不超过25字"
		id := "old"
		if n == 3 {
			// 恢复同一身份后才放行旧模型，确保只收到新任务的事件。
			close(p.release)
			<-p.returned
			id = "new"
			text = "你在第 1 轮被投出局了。\n第1轮 3号 甲：「很宽」\n\n请说一句遗言，不超过 35 个字"
		}
		wsjson.Write(ctx, c, packet{"type": "req", "id": id, "method": "chat.send", "params": packet{"session_key": "g:a", "bcs_session_id": "g:a", "message": packet{"content": text}}})
		for {
			var f packet
			if wsjson.Read(ctx, c, &f) != nil {
				return
			}
			if f["method"] == "bot.status" {
				if final.Load() {
					wsjson.Write(ctx, c, packet{"type": "res", "id": f["id"], "ok": false})
					return
				}
				continue
			}
			if n == 1 {
				select {
				case <-p.started:
				case <-ctx.Done():
					t.Error("no task")
				}
				return
			}
			if f["type"] == "event" {
				payload := f["payload"].(packet)
				if payload["runId"] != "new" || payload["content"] != "怀疑3号「很宽」" || final.Swap(true) {
					t.Error("replay or missing session")
				}
			}
		}
	})
	cfg.Timeout = 4 * time.Second
	if err := run(ctx, cfg, p, 50*time.Millisecond, 5*time.Millisecond); err != controlFailure || count.Load() != 3 || !final.Load() {
		t.Fatal("control rejection", err, count.Load())
	}
}
