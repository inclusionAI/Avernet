package runtime

import (
	"context"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"testing"
	"time"
)

func TestLate(t *testing.T) {
	for _, mode := range []string{"local", "server", "disconnect", "uncooperative"} {
		t.Run(mode, func(t *testing.T) {
			started := make(chan struct{})
			release := make(chan struct{})
			returned := make(chan struct{})
			r, ch := setup(t, func(ctx context.Context, _ *domain.Task) (string, error) {
				close(started)
				<-release
				defer close(returned)
				return "旧结果", nil
			})
			f := req("old", "g:a")
			ms := int64(40)
			if mode == "local" {
				r.budget = 40 * time.Millisecond
			} else if mode == "server" {
				f.Params.Timeout = &ms
			}
			r.abortWait = 30 * time.Millisecond
			r.Dispatch(f)
			next(t, ch)
			select {
			case <-started:
			case <-time.After(time.Second):
				t.Fatal("model not started")
			}
			switch mode {
			case "disconnect":
				r.Close()
			case "uncooperative":
				r.Dispatch(abortFrame("abort", "g:a", "old"))
				if next(t, ch)["ok"] != false {
					t.Fatal("false acknowledgement")
				}
				<-r.Done()
			default:
				if payload(next(t, ch))["state"] != "error" {
					t.Fatal("missing timeout")
				}
			}
			r.Close()
			// 新连接可对旧请求回 ACK，但绝不重算，迟到结果不能取得新连接的写权限。
			newRun := New(t.Context(), nil, func(f Frame) error { ch <- f; return nil }, r.mem, time.Second)
			defer newRun.Close()
			newRun.Dispatch(f)
			if payload(next(t, ch))["run_id"] != "old" {
				t.Fatal()
			}
			close(release)
			<-returned
			select {
			case <-ch:
				t.Fatal("late result")
			case <-time.After(15 * time.Millisecond):
			}
		})
	}
}
func TestWriteFailure(t *testing.T) {
	r := New(t.Context(), nil, func(Frame) error { return context.Canceled }, NewMemory(), time.Second)
	r.Dispatch(req("r", "s"))
	if r.ctx.Err() == nil {
		t.Fatal("failed ACK must close connection")
	}
}
