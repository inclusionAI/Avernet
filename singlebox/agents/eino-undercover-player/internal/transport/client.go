package transport

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/config"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/protocol"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/runtime"
)

var controlFailure = errors.New("BCN control request rejected")

func Run(ctx context.Context, cfg config.Config, p runtime.Player) error {
	return run(ctx, cfg, p, time.Minute, time.Second)
}
func run(ctx context.Context, cfg config.Config, p runtime.Player, heartbeat, initial time.Duration) error {
	memory := runtime.NewMemory()
	delay := initial
	for ctx.Err() == nil {
		c, err := connect(ctx, cfg)
		if err == nil {
			log.Print("Eino player connected; engine ready")
			delay = initial
			err = serve(ctx, c, cfg.Timeout, p, memory, heartbeat)
		}
		if ctx.Err() != nil {
			return nil
		}
		if err != errRetry {
			return err
		}
		log.Print("BCN 暂时不可用，保留身份等待重连")
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(delay):
			delay = min(2*delay, 30*time.Second)
		}
	}
	return nil
}

type writeRequest struct {
	frame  runtime.Frame
	result chan error
}

func serve(parent context.Context, c *websocket.Conn, budget time.Duration, p runtime.Player, m *runtime.Memory, heartbeat time.Duration) error {
	ctx, cancel := context.WithCancel(parent)
	defer c.CloseNow()
	defer cancel()
	queue := make(chan writeRequest)
	send := func(f runtime.Frame) error {
		q := writeRequest{f, make(chan error, 1)}
		select {
		case queue <- q:
		case <-ctx.Done():
			return ctx.Err()
		}
		select {
		case err := <-q.result:
			return err
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	r := runtime.New(ctx, p, send, m, budget)
	defer r.Close()
	// 本连接独占写队列。回执写完才允许执行，断线后丢弃旧队列。
	go func() {
		tick := time.NewTicker(heartbeat)
		defer tick.Stop()
		defer cancel()
		counter := 0
		for {
			var q writeRequest
			select {
			case <-r.Done():
				return
			case q = <-queue:
			case <-tick.C:
				counter++
				q.frame = runtime.Frame{"type": "req", "method": "bot.status", "params": runtime.Frame{}, "id": fmt.Sprintf("status-%d", counter)}
			}
			writeCtx, stop := context.WithTimeout(ctx, 10*time.Second)
			err := wsjson.Write(writeCtx, c, q.frame)
			stop()
			if q.result != nil {
				q.result <- err
			}
			if err != nil {
				return
			}
		}
	}()
	for {
		_, raw, err := c.Read(ctx)
		if err != nil {
			return errRetry
		}
		var f protocol.Frame
		if json.Unmarshal(raw, &f) != nil {
			if f.ID == "" {
				return controlFailure
			}
			r.Reject(f.ID, "invalid_request")
			continue
		}
		if f.Type == "res" && !f.OK {
			return controlFailure
		}
		r.Dispatch(&f)
	}
}
