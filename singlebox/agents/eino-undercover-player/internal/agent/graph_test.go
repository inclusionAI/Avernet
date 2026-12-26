package agent

import (
	"context"
	"github.com/cloudwego/eino/components/model"
	"github.com/cloudwego/eino/schema"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"strings"
	"testing"
)

type fake struct {
	model.BaseChatModel
	call func(context.Context, []*schema.Message) (string, error)
}

func (f fake) Generate(ctx context.Context, in []*schema.Message, _ ...model.Option) (*schema.Message, error) {
	s, err := f.call(ctx, in)
	return schema.AssistantMessage(s, nil), err
}
func TestRoutes(t *testing.T) {
	for _, tc := range []struct {
		k                domain.Kind
		route, raw, want string
	}{
		{domain.Ready, "route ready", "", domain.ReadyText},
		{domain.Speech, "route speech model parse validate format", `{"text":"轻便"}`, "轻便"},
		{domain.Eulogy, "route eulogy model parse validate format", `{"text":"怀疑3号「轻便」"}`, "怀疑3号「轻便」"},
		{domain.Vote, "route vote model parse validate format", `{"target":3}`, "我投3号"},
	} {
		calls := 0
		g, err := New(t.Context(), fake{call: func(context.Context, []*schema.Message) (string, error) { calls++; return tc.raw, nil }})
		if err != nil {
			t.Fatal(err)
		}
		a := &attempt{task: &domain.Task{Kind: tc.k, Round: 1, Private: domain.Private{Seat: 2, Word: "气球"}, History: []domain.Line{{Seat: 3, Text: "轻便"}}, Limit: 25, Alive: []int{3}, Candidates: []int{3}}}
		out, err := g.run.Invoke(t.Context(), a)
		t.Log(a.trace)
		if err != nil || out != tc.want || strings.Join(a.trace, " ") != tc.route || calls != strings.Count(tc.route, "model") {
			t.Fatalf("%v %s %d", err, out, calls)
		}
	}
}
