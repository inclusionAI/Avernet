package agent

import (
	"context"
	"errors"
	"github.com/cloudwego/eino/schema"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"strings"
	"testing"
)

func TestStrict(t *testing.T) {
	for _, s := range []string{`{}`, `{"target":1,"target":null}`, `{"target":null,"why":1}`, `{"Target":3}`, `{"target":"3"}`, `{"target":1.1}`, `{"target":3}{}`, `null`} {
		if _, err := decode(s, domain.Vote); err == nil {
			t.Error(s)
		}
	}
	if a, e := decode(`{"target":null}`, domain.Vote); e != nil || a.Target != nil {
		t.Fatal("explicit abstention")
	}
}
func TestRepair(t *testing.T) {
	for _, mode := range []string{"repair", "exhaust", "failure", "cancel"} {
		t.Run(mode, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			calls := 0
			g, err := New(ctx, fake{call: func(_ context.Context, p []*schema.Message) (string, error) {
				calls++
				if calls > 1 && (!strings.Contains(p[0].Content, "修正") || strings.Contains(p[0].Content, "draft")) {
					t.Error("unsafe retry")
				}
				switch mode {
				case "repair":
					if calls == 2 {
						return `{"target":4}`, nil
					}
				case "failure":
					return "", errors.New("draft")
				case "cancel":
					cancel()
				}
				return `{"target":2,"draft":true}`, nil
			}})
			if err != nil {
				t.Fatal(err)
			}
			d := &domain.Task{Kind: domain.Vote, Limit: 10, PK: true, Private: domain.Private{Seat: 2}, Alive: []int{4}, Candidates: []int{4}}
			a := &attempt{task: d}
			if mode == "repair" {
				out, e := g.run.Invoke(ctx, a)
				t.Log(a.trace)
				if e != nil || out != "我投4号" || calls != 2 || strings.Join(a.trace, " ") != "route vote model parse validate repair route vote model parse validate format" {
					t.Fatal(out, e, calls)
				}
				return
			}
			out, e := g.Answer(ctx, d)
			want := 1
			if mode == "exhaust" {
				want = 3
			}
			if out != "" || e == nil || strings.Contains(e.Error(), "draft") || calls != want {
				t.Fatal(out, e, calls)
			}
		})
	}
}
