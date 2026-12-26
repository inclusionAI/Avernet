package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

func TestLocalPlayer(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	var calls atomic.Int32
	type packet = map[string]any
	mux := http.NewServeMux()
	mux.HandleFunc("/v1/chat/completions", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Model    string
			Messages []struct{ Content string }
		}
		if r.Header.Get("Authorization") != "Bearer mock" || json.NewDecoder(r.Body).Decode(&req) != nil || req.Model != "local" || len(req.Messages) != 2 || strings.Contains(req.Messages[1].Content, "不要传入") {
			t.Error("model request")
		}
		calls.Add(1)
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"choices":[{"message":{"role":"assistant","content":"{\"target\":4}"},"finish_reason":"stop"}]}`)
	})
	mux.HandleFunc("/bots/onboard", func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, `{"onboarded":true}`) })
	done := make(chan bool, 1)
	mux.HandleFunc("/ws/bot", func(w http.ResponseWriter, r *http.Request) {
		c, e := websocket.Accept(w, r, nil)
		if e != nil {
			t.Error(e)
			return
		}
		defer c.CloseNow()
		defer cancel()
		var connect, ack, event packet
		if wsjson.Read(ctx, c, &connect) != nil || connect["method"] != "bot.connect" {
			t.Error("missing connect")
			return
		}
		wsjson.Write(ctx, c, packet{"type": "res", "id": "connect", "ok": true, "payload": packet{"protocol_version": 3, "token": "local", "bot_uuid": "bot", "capabilities": packet{"unified_run_events": true, "canonical_session_id": true}}})
		// 真实 Eino 适配器只访问本机模型，票面经统一事件返回。
		text := `[State Machine Task]
node_id: vote_2
display_name: 2号投票

[Input]
{"alive":["2号 甲","4号 乙"],"history":[{"round":1,"speeches":[{"seat":4,"text":"每天都能看到"}]}]}

[Upstream Outputs]
不要传入

[Instruction]
第 1 轮PK 投票。只输出「我投N号」（阿拉伯数字），禁止弃权，不超过 10 字。
你是 2 号，词是【松树】。全场：2号、4号。
可以投：4号；不能投自己。`
		wsjson.Write(ctx, c, packet{"type": "req", "method": "chat.send", "id": "r", "params": packet{"session_key": "g:a", "bcs_session_id": "g:a", "message": packet{"content": text}}})
		if wsjson.Read(ctx, c, &ack) != nil || ack["ok"] != true || ack["payload"].(packet)["run_id"] != "r" || wsjson.Read(ctx, c, &event) != nil {
			t.Error("ACK or event")
			return
		}
		p := event["payload"].(packet)
		done <- p["state"] == "final" && p["content"] == "我投4号" && p["sessionId"] == "g:a"
	})
	srv := httptest.NewServer(mux)
	defer srv.Close()
	env := []string{"PLAYER_NAME=local", "PLAYER_BCS_WS_URL=ws" + strings.TrimPrefix(srv.URL, "http") + "/ws/bot", "PLAYER_BCS_API_URL=" + srv.URL,
		"PLAYER_STATE_FILE=" + filepath.Join(t.TempDir(), "identity.json"), "PLAYER_MODEL_BASE_URL=" + srv.URL + "/v1", "PLAYER_MODEL=local", "PLAYER_MODEL_API_KEY=mock", "PLAYER_TIMEOUT=5s"}
	if err := run(ctx, env); err != nil {
		t.Fatal(err)
	}
	if len(done) != 1 || !<-done || calls.Load() != 1 {
		t.Fatal("expected one valid vote")
	}
}
