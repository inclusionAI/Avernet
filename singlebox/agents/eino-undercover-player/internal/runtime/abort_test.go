package runtime

import (
	"context"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/protocol"
	"strings"
	"testing"
)

func abortFrame(id, s, run string) *protocol.Frame {
	f := req(id, s)
	f.Method = "chat.abort"
	f.Params.RunID = run
	return f
}
func TestAbort(t *testing.T) {
	started := make(chan struct{})
	stopped := make(chan struct{})
	release := make(chan struct{})
	r, ch := setup(t, func(ctx context.Context, d *domain.Task) (string, error) {
		if d.Word == "松树" {
			close(started)
			<-ctx.Done()
			close(stopped)
			<-release
		}
		return "迟到", nil
	})
	r.Dispatch(req("a", "g:a"))
	next(t, ch)
	<-started
	for _, f := range []*protocol.Frame{abortFrame("x", "g:a", "z"), abortFrame("x", "g:b", "a")} {
		r.Dispatch(f)
		if next(t, ch)["ok"] != false {
			t.Fatal("invalid abort")
		}
	}
	r.Dispatch(abortFrame("stop", "g:a", "a"))
	<-stopped
	r.Dispatch(abortFrame("repeat", "g:a", "a"))
	if len(ch) != 0 {
		t.Fatal("premature confirmation")
	}
	// 取消尚在等待时，另一运行可以独立完成。
	b := req("b", "g:b")
	b.Params.Message.Content = []byte(strings.Replace(string(b.Params.Message.Content), "松树", "橘子", 1))
	r.Dispatch(b)
	next(t, ch)
	if payload(next(t, ch))["state"] != "final" {
		t.Fatal()
	}
	close(release)
	if payload(next(t, ch))["state"] != "aborted" {
		t.Fatal()
	}
	for _, n := range []int{1, 0} {
		p := payload(next(t, ch))
		ids := p["aborted_run_ids"].([]string)
		if p["aborted"] != true || len(ids) != n || n == 1 && ids[0] != "a" {
			t.Fatal(p)
		}
	}
	for _, id := range []string{"a", "b"} {
		r.Dispatch(abortFrame("late", "g:"+id, id))
		if len(payload(next(t, ch))["aborted_run_ids"].([]string)) != 0 {
			t.Fatal()
		}
	}
}
