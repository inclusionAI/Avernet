package main

import (
	"context"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"

	"github.com/cloudwego/eino-ext/components/model/openai"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/agent"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/config"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/transport"
)

func run(ctx context.Context, env []string) error {
	cfg, err := config.Load(env)
	if err != nil {
		return err
	}
	// 只在入口选择具体模型。私有任务不能跟随 HTTP 重定向。
	m, err := openai.NewChatModel(ctx, &openai.ChatModelConfig{
		Model: cfg.Model, APIKey: cfg.APIKey, BaseURL: cfg.ModelBaseURL,
		HTTPClient: &http.Client{Timeout: cfg.Timeout, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
	})
	if err != nil {
		return errors.New("model initialization failed")
	}
	graph, err := agent.New(ctx, m)
	if err != nil {
		return errors.New("Eino graph compilation failed")
	}
	return transport.Run(ctx, cfg, graph)
}
func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	err := run(ctx, os.Environ())
	stop()
	if err != nil {
		log.Print(err)
		os.Exit(1)
	}
}
