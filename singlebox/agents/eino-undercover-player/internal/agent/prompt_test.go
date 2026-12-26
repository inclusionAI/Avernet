package agent

import (
	"context"
	"github.com/cloudwego/eino/schema"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"strings"
	"sync"
	"testing"
)

func TestPrompt(t *testing.T) {
	d := &domain.Task{Kind: domain.Speech, PK: true, Private: domain.Private{Word: "私有"}, History: []domain.Line{{Seat: 2, Text: "公开原话"}}, PublishedVotes: "票面素材", Upstream: "父节点"}
	for i, w := range []string{"4种", "3种", "2种"} {
		d.Round = i + 1
		p := prompt(&attempt{task: d})
		if !strings.Contains(p[0].Content, w) || !strings.Contains(p[1].Content, "票面素材") || !strings.Contains(p[1].Content, "父节点") {
			t.Error(w)
		}
	}
	for _, k := range []domain.Kind{domain.Vote, domain.Eulogy} {
		d.Kind = k
		p := prompt(&attempt{task: d})
		if !strings.Contains(p[1].Content, "公开原话") || strings.Contains(p[1].Content, "票面素材") || strings.Contains(p[1].Content, "父节点") || k == domain.Eulogy && strings.Contains(p[0].Content, "私有") {
			t.Error(k)
		}
	}
}
func TestConcurrent(t *testing.T) {
	// 从各次调用的私有输入决定不同答案，检查图复用时的隔离。
	g, err := New(t.Context(), fake{call: func(_ context.Context, p []*schema.Message) (string, error) {
		if strings.Contains(p[0].Content, "纸船") {
			return `{"text":"轻巧"}`, nil
		}
		return `{"text":"圆润"}`, nil
	}})
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for i := range 20 {
		wg.Go(func() {
			d := &domain.Task{Kind: domain.Speech, Limit: 25, Round: 1}
			d.Word = []string{"纸船", "皮球"}[i%2]
			if s, e := g.Answer(t.Context(), d); e != nil || s != []string{"轻巧", "圆润"}[i%2] {
				t.Errorf("task %d", i)
			}
		})
	}
	wg.Wait()
}
