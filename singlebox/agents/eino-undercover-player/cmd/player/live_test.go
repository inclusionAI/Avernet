//go:build live

package main

import (
	"context"
	"net/http"
	"os"
	"testing"

	"github.com/cloudwego/eino-ext/components/model/openai"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/agent"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/config"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
)

// 仅显式选中 live 标签后调用已配置的模型。合成样例不代表真实对局。
func TestLivePlayer(t *testing.T) {
	cfg, err := config.Load(os.Environ())
	if err != nil {
		t.Fatal(err)
	}
	m, err := openai.NewChatModel(t.Context(), &openai.ChatModelConfig{
		Model: cfg.Model, APIKey: cfg.APIKey, BaseURL: cfg.ModelBaseURL,
		HTTPClient: &http.Client{Timeout: cfg.Timeout, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
	})
	if err != nil {
		t.Fatal("模型初始化失败")
	}
	g, err := agent.New(t.Context(), m)
	if err != nil {
		t.Fatal("图初始化失败")
	}
	for _, name := range []string{"speech", "vote", "pk"} {
		t.Run(name, func(t *testing.T) {
			d := &domain.Task{Kind: domain.Speech, Private: domain.Private{Seat: 2, Word: "松树"}, Round: 1, Limit: 25}
			if name != "speech" {
				d.Kind = domain.Vote
				d.PK = name == "pk"
				d.AllowAbstain = !d.PK
				d.Limit = 10
				d.Alive = []int{1, 2, 4}
				d.Candidates = []int{1, 4}
				if d.PK {
					d.Candidates = []int{2, 4, 5}
				}
				d.History = []domain.Line{{Round: 1, Seat: 1, Text: "一年四季都能看见绿色"}, {Round: 1, Seat: 4, Text: "到了冬天只剩光秃秃的枝干"}}
			}
			ctx, cancel := context.WithTimeout(t.Context(), cfg.Timeout)
			defer cancel()
			out, err := g.Answer(ctx, d)
			if err != nil || out == "" {
				t.Fatal("模型未在预算内交付合规答案")
			}
			if d.PK && out != "我投4号" {
				t.Fatal("PK 票面错误")
			}
			if name == "vote" && out != "我投1号" && out != "我投4号" {
				t.Fatal("普通票面错误")
			}
		})
	}
}
