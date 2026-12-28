package runtime

import (
	"context"
	"encoding/json"
	"errors"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/protocol"
	"strings"
	"testing"
	"time"
)

type player func(context.Context, *domain.Task) (string, error)

func (p player) Answer(ctx context.Context, d *domain.Task) (string, error) { return p(ctx, d) }

const speech = "[State Machine Task]\nnode_id: speak_2\n\n[Input]\n{}\n\n[Upstream Outputs]\n(none)\n\n[Instruction]\n你是2号，你的词是【松树】。第1轮发言。不超过25字"

func req(id, s string) *protocol.Frame {
	f := &protocol.Frame{Type: "req", Method: "chat.send", ID: id}
	f.Params.Session = s
	f.Params.Canonical = s
	f.Params.Message.Content, _ = json.Marshal(speech)
	return f
}
func setup(t *testing.T, p player) (*Runtime, chan Frame) {
	ch := make(chan Frame, 30)
	r := New(t.Context(), p, func(f Frame) error { ch <- f; return nil }, NewMemory(), time.Second)
	t.Cleanup(r.Close)
	return r, ch
}
func next(t *testing.T, ch chan Frame) Frame {
	t.Helper()
	select {
	case f := <-ch:
		return f
	case <-time.After(2 * time.Second):
		t.Fatal("frame timeout")
		return nil
	}
}
func payload(f Frame) Frame { return f["payload"].(Frame) }
func TestDelivery(t *testing.T) {
	started := make(chan struct{}, 2)
	release := make(chan struct{})
	r, ch := setup(t, func(ctx context.Context, d *domain.Task) (string, error) {
		started <- struct{}{}
		<-release
		return "常见", nil
	})
	f := req("r", "g:a")
	r.Dispatch(f)
	<-started
	if len(ch) != 1 || payload(next(t, ch))["run_id"] != "r" {
		t.Fatal("ACK before model")
	}
	r.Dispatch(f)
	if payload(next(t, ch))["run_id"] != "r" {
		t.Fatal()
	}
	r.Dispatch(req("r", "g:b"))
	if next(t, ch)["ok"] != false {
		t.Fatal()
	}
	close(release)
	event := next(t, ch)
	p := payload(event)
	if event["event"] != "chat" || event["seq"] != 1 || p["seq"] != 1 || p["runId"] != "r" || p["sessionId"] != "g:a" || p["state"] != "final" || p["content"] != "常见" || p["ts"].(int64) < time.Now().Add(-time.Minute).UnixMilli() || len(p) != 7 {
		t.Fatal(event)
	}
	r.Dispatch(f)
	if next(t, ch)["ok"] != true || len(started) != 0 || len(ch) != 0 {
		t.Fatal("replay")
	}
	f.Params.Canonical = "bad"
	r.Dispatch(f)
	if next(t, ch)["ok"] != false {
		t.Fatal()
	}
	r.Dispatch(req("x", ""))
	if next(t, ch)["ok"] != false {
		t.Fatal()
	}
}
func TestFailure(t *testing.T) {
	r, ch := setup(t, func(context.Context, *domain.Task) (string, error) { return "secret", errors.New("secret") })
	r.Dispatch(req("r", "g:a"))
	next(t, ch)
	e := next(t, ch)
	data, _ := json.Marshal(e)
	if payload(e)["state"] != "error" || strings.Contains(string(data), "secret") {
		t.Fatal("unsafe error")
	}
}
