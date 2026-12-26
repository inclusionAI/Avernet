// Package agent compiles the player's per-task Eino graph.
package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/cloudwego/eino/components/model"
	"github.com/cloudwego/eino/compose"
	"github.com/cloudwego/eino/schema"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
)

type Graph struct {
	run compose.Runnable[*attempt, string]
}
type attempt struct {
	task   *domain.Task
	answer domain.Answer
	tries  int
	fault  error
	trace  []string
}

var failed = errors.New("player decision failed")

func (g *Graph) Answer(ctx context.Context, t *domain.Task) (string, error) {
	out, err := g.run.Invoke(ctx, &attempt{task: t})
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	// Eino 的错误可能嵌入模型请求，不能交给日志或传输层。
	if err != nil || out == "" {
		return "", failed
	}
	return out, nil
}

func New(ctx context.Context, m model.BaseChatModel) (*Graph, error) {
	// 每次 Invoke 单独保存跨模型节点的上下文。
	type local struct{ current *attempt }
	g := compose.NewGraph[*attempt, string](compose.WithGenLocalState(func(context.Context) *local { return &local{} }))
	route := compose.InvokableLambda(func(_ context.Context, a *attempt) (*attempt, error) {
		a.trace = append(a.trace, "route")
		return a, nil
	})
	if err := g.AddLambdaNode("route", route, compose.WithStatePreHandler(func(_ context.Context, a *attempt, s *local) (*attempt, error) { s.current = a; return a, nil })); err != nil {
		return nil, err
	}
	for _, name := range []string{"speech", "eulogy", "vote"} {
		if err := g.AddLambdaNode(name, compose.InvokableLambda(func(ctx context.Context, a *attempt) ([]*schema.Message, error) {
			a.trace = append(a.trace, name)
			return prompt(a), ctx.Err()
		})); err != nil {
			return nil, err
		}
	}
	if err := g.AddChatModelNode("model", m, compose.WithStatePreHandler(func(ctx context.Context, in []*schema.Message, s *local) ([]*schema.Message, error) {
		a := s.current
		a.trace = append(a.trace, "model")
		a.tries++
		return in, ctx.Err()
	})); err != nil {
		return nil, err
	}
	nodes := map[string]*compose.Lambda{
		"ready": compose.InvokableLambda(func(_ context.Context, a *attempt) (string, error) {
			a.trace = append(a.trace, "ready")
			return domain.ReadyText, nil
		}),
		"parse": compose.InvokableLambda(func(ctx context.Context, msg *schema.Message) (*attempt, error) {
			var a *attempt
			if err := compose.ProcessState(ctx, func(_ context.Context, s *local) error { a = s.current; return nil }); err != nil {
				return nil, err
			}
			a.trace = append(a.trace, "parse")
			if msg == nil {
				return nil, failed
			}
			a.answer, a.fault = decode(msg.Content, a.task.Kind)
			return a, ctx.Err()
		}),
		"validate": compose.InvokableLambda(func(_ context.Context, a *attempt) (*attempt, error) {
			a.trace = append(a.trace, "validate")
			if a.fault == nil {
				if a.task.Kind == domain.Vote {
					a.answer.Text, a.fault = a.task.Ballot(a.answer.Target)
				} else {
					a.fault = a.task.CheckText(a.answer.Text)
				}
			}
			return a, nil
		}),
		"repair": compose.InvokableLambda(func(ctx context.Context, a *attempt) (*attempt, error) {
			a.trace = append(a.trace, "repair")
			a.answer = domain.Answer{}
			return a, ctx.Err()
		}),
		"format": compose.InvokableLambda(func(_ context.Context, a *attempt) (string, error) {
			a.trace = append(a.trace, "format")
			return a.answer.Text, nil
		}),
	}
	for name, node := range nodes {
		if err := g.AddLambdaNode(name, node); err != nil {
			return nil, err
		}
	}
	for _, edge := range [][2]string{{compose.START, "route"}, {"ready", compose.END}, {"speech", "model"}, {"vote", "model"}, {"eulogy", "model"}, {"model", "parse"}, {"parse", "validate"}, {"repair", "route"}, {"format", compose.END}} {
		if err := g.AddEdge(edge[0], edge[1]); err != nil {
			return nil, err
		}
	}
	if err := g.AddBranch("route", compose.NewGraphBranch(func(_ context.Context, a *attempt) (string, error) {
		switch a.task.Kind {
		case domain.Ready:
			return "ready", nil
		case domain.Vote:
			return "vote", nil
		case domain.Speech:
			return "speech", nil
		case domain.Eulogy:
			return "eulogy", nil
		}
		return "", failed
	}, map[string]bool{"ready": true, "vote": true, "speech": true, "eulogy": true})); err != nil {
		return nil, err
	}
	if err := g.AddBranch("validate", compose.NewGraphBranch(func(_ context.Context, a *attempt) (string, error) {
		if a.fault == nil {
			return "format", nil
		}
		if a.tries >= 3 {
			return "", failed
		}
		return "repair", nil
	}, map[string]bool{"repair": true, "format": true})); err != nil {
		return nil, err
	}
	run, err := g.Compile(ctx, compose.WithMaxRunSteps(24))
	if err != nil {
		return nil, err
	}
	return &Graph{run}, nil
}

func prompt(a *attempt) []*schema.Message {
	t := a.task
	rule := fmt.Sprintf("你是%d号，任务%s，最多%d字。只交单字段 JSON text。", t.Seat, t.Kind, t.MaxChars())
	if t.Kind == domain.Vote {
		rule = fmt.Sprintf("只交 JSON target，候选%v，允许弃权%t", t.Targets(), t.CanAbstain())
	}
	data, _ := json.Marshal(t.History)
	return []*schema.Message{schema.SystemMessage(rule), schema.UserMessage(string(data))}
}

func decode(raw string, k domain.Kind) (domain.Answer, error) {
	var a domain.Answer
	err := json.Unmarshal([]byte(raw), &a)
	if err != nil {
		return domain.Answer{}, errors.New("仅输出 JSON")
	}
	return a, nil
}
