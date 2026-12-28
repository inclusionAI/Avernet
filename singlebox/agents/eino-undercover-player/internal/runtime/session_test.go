package runtime

import (
	"context"
	"encoding/json"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"testing"
)

func TestSession(t *testing.T) {
	r, ch := setup(t, func(_ context.Context, d *domain.Task) (string, error) {
		if d.Word != "松树" {
			t.Error("wrong word")
		}
		return "完成", nil
	})
	r.mem.limit = 1
	r.Dispatch(req("r", "g:a"))
	next(t, ch)
	next(t, ch)
	f := req("observe", "g:b")
	f.Method = "chat.inject"
	r.Dispatch(f)
	if len(payload(next(t, ch))) != 0 {
		t.Fatal()
	}
	f.Method = "chat.history"
	r.Dispatch(f)
	p := payload(next(t, ch))
	if p["session_key"] != "g:b" || len(p["messages"].([]any)) != 0 {
		t.Fatal()
	}
	// 同群第二局不能继承第一局信息，注入的正文也不能提供词牌。
	f.Method = "chat.send"
	f.Params.Message.Content, _ = json.Marshal("你在第 1 轮被投出局了。\n第1轮 4号 某人：「轻便」\n\n请说一句遗言，不超过 35 个字")
	r.Dispatch(f)
	if next(t, ch)["ok"] != false {
		t.Fatal()
	}
	r.Dispatch(req("other", "g:b"))
	if next(t, ch)["ok"] != false {
		t.Fatal("capacity")
	}
	f.Params.Session = "g:a"
	f.Params.Canonical = "g:a"
	r.Dispatch(f)
	if next(t, ch)["ok"] != true || payload(next(t, ch))["state"] != "final" {
		t.Fatal()
	}
}
