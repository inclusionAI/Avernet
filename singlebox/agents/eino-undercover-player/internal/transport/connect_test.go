package transport

import (
	"context"
	"fmt"
	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/config"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type packet = map[string]any

func handshake() packet {
	return packet{"type": "res", "id": "connect", "ok": true, "payload": packet{"token": "test-only", "bot_uuid": "player1", "protocol_version": 3, "capabilities": packet{"unified_run_events": true, "canonical_session_id": true}}}
}
func mockBCS(t *testing.T, onboard bool, handle func(context.Context, *websocket.Conn, packet)) config.Config {
	mux := http.NewServeMux()
	mux.HandleFunc("/bots/onboard", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.Header.Get("Authorization") != "Bearer test-only" {
			t.Error("wrong registration")
		}
		fmt.Fprintf(w, `{"onboarded":%t,"message":"private-marker"}`, onboard)
	})
	mux.HandleFunc("/ws/bot", func(w http.ResponseWriter, r *http.Request) {
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.CloseNow()
		ctx, cancel := context.WithTimeout(t.Context(), 6*time.Second)
		defer cancel()
		var f packet
		if wsjson.Read(ctx, c, &f) != nil || f["method"] != "bot.connect" || f["params"].(packet)["protocol_version"] != float64(3) {
			t.Error("handshake")
			return
		}
		handle(ctx, c, f["params"].(packet))
	})
	server := httptest.NewServer(mux)
	t.Cleanup(server.Close)
	return config.Config{Name: "测试", BCSAPIURL: server.URL, BCSWSURL: "ws" + strings.TrimPrefix(server.URL, "http") + "/ws/bot", StateFile: filepath.Join(t.TempDir(), "state", "identity.json")}
}
func TestConnect(t *testing.T) {
	for _, mode := range []string{"ok", "version", "caps", "changed", "write", "onboard", "bound", "rejected"} {
		t.Run(mode, func(t *testing.T) {
			cfg := mockBCS(t, mode != "onboard", func(ctx context.Context, c *websocket.Conn, params packet) {
				f := handshake()
				p := f["payload"].(packet)
				switch mode {
				case "bound":
					t.Error("dialed with wrong endpoint")
				case "version":
					p["protocol_version"] = 2
				case "caps":
					delete(p, "capabilities")
				case "changed":
					p["bot_uuid"] = "other"
				case "rejected":
					f["ok"] = false
					f["error"] = packet{"message": "private-marker"}
				}
				wsjson.Write(ctx, c, f)
			})
			if mode == "changed" || mode == "bound" {
				endpoint := cfg.BCSWSURL
				if mode == "bound" {
					endpoint += "x"
				}
				if err := save(cfg.StateFile, identity{endpoint, "test-only", "player1"}); err != nil {
					t.Fatal(err)
				}
			}
			if mode == "write" {
				// 父路径是普通文件，无法创建身份目录。
				if err := os.WriteFile(filepath.Dir(cfg.StateFile), nil, 0600); err != nil {
					t.Fatal(err)
				}
				if save(cfg.StateFile, identity{}) != errSave {
					t.Fatal("write failure ignored")
				}
			}
			c, err := connect(t.Context(), cfg)
			if c != nil {
				defer c.CloseNow()
			}
			if mode == "ok" {
				id, e := load(cfg)
				if err != nil || e != nil || id.UUID != "player1" || id.Token != "test-only" {
					t.Fatal(err, e)
				}
			} else if err == nil || strings.Contains(err.Error(), "private-marker") || strings.Contains(err.Error(), "test-only") {
				t.Fatal("unsafe or missing error")
			}
		})
	}
}
