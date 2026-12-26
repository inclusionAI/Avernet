// Package transport owns identity, registration and the BCN socket.
package transport

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/config"
)

type identity struct {
	Endpoint string `json:"endpoint"`
	Token    string `json:"token"`
	UUID     string `json:"bot_uuid"`
}

var (
	errIdentity = errors.New("invalid or mismatched BCN identity")
	errSave     = errors.New("cannot persist BCN identity")
	errProtocol = errors.New("BCN V3 handshake rejected")
	errOnboard  = errors.New("BCN onboarding failed")
	errRetry    = errors.New("BCN connection unavailable")
)

func load(cfg config.Config) (identity, error) {
	var id identity
	raw, err := os.ReadFile(cfg.StateFile)
	if errors.Is(err, os.ErrNotExist) {
		return id, nil
	}
	if err != nil || json.Unmarshal(raw, &id) != nil || id.Endpoint != cfg.BCSWSURL || strings.TrimSpace(id.Token) == "" || strings.TrimSpace(id.UUID) == "" {
		return identity{}, errIdentity
	}
	return id, nil
}
func save(path string, id identity) error {
	dir := filepath.Dir(path)
	if os.MkdirAll(dir, 0700) != nil {
		return errSave
	}
	// 与目标同目录，写入和同步成功后才替换身份文件。
	f, err := os.CreateTemp(dir, ".identity-*")
	if err != nil {
		return errSave
	}
	defer os.Remove(f.Name())
	if err = json.NewEncoder(f).Encode(id); err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err != nil || closeErr != nil {
		return errSave
	}
	if os.Rename(f.Name(), path) != nil {
		return errSave
	}
	return nil
}

func onboard(ctx context.Context, cfg config.Config, id identity, client *http.Client) error {
	data, _ := json.Marshal(map[string]any{"name": cfg.Name, "summary": "Eino 谁是卧底玩家", "skills": []string{}, "domains": []string{}, "scopes": []string{}})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, cfg.BCSAPIURL+"/bots/onboard", bytes.NewReader(data))
	if err != nil {
		return errOnboard
	}
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		return errOnboard
	}
	defer resp.Body.Close()
	var result struct {
		Onboarded bool
		UUID      string `json:"bot_uuid"`
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil || resp.StatusCode/100 != 2 || json.Unmarshal(raw, &result) != nil || !result.Onboarded || result.UUID != "" && result.UUID != id.UUID {
		return errOnboard
	}
	return nil
}

func connect(parent context.Context, cfg config.Config) (*websocket.Conn, error) {
	old, err := load(cfg)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(parent, 15*time.Second)
	defer cancel()
	// 严禁跨地址重定向带走身份。
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	c, _, err := websocket.Dial(ctx, cfg.BCSWSURL, &websocket.DialOptions{HTTPClient: client})
	if err != nil {
		return nil, errRetry
	}
	c.SetReadLimit(1 << 20)
	ready := false
	defer func() {
		if !ready {
			c.CloseNow()
		}
	}()
	params := map[string]any{"protocol_version": 3, "client_kind": "eino-undercover"}
	if old.Token != "" {
		params["token"] = old.Token
	}
	if wsjson.Write(ctx, c, map[string]any{"type": "req", "id": "connect", "method": "bot.connect", "params": params}) != nil {
		return nil, errRetry
	}
	var reply struct {
		Type, ID string
		OK       bool
		Error    struct{ Code string }
		Payload  struct {
			Token   string
			UUID    string `json:"bot_uuid"`
			Version int    `json:"protocol_version"`
			Caps    struct {
				Events  bool `json:"unified_run_events"`
				Session bool `json:"canonical_session_id"`
			} `json:"capabilities"`
		}
	}
	if wsjson.Read(ctx, c, &reply) != nil {
		return nil, errRetry
	}
	if reply.Type != "res" || reply.ID != "connect" {
		return nil, errProtocol
	}
	if !reply.OK && reply.Error.Code == "already_connected" {
		return nil, errRetry
	}
	p := reply.Payload
	if !reply.OK || p.Version != 3 || !p.Caps.Events || !p.Caps.Session {
		return nil, errProtocol
	}
	id := identity{cfg.BCSWSURL, p.Token, p.UUID}
	if strings.TrimSpace(id.UUID) == "" || strings.TrimSpace(id.Token) == "" || old.Token != "" && old != id {
		return nil, errIdentity
	}
	if old.Token == "" {
		if err := save(cfg.StateFile, id); err != nil {
			return nil, err
		}
	}
	if err := onboard(ctx, cfg, id, client); err != nil {
		return nil, err
	}
	ready = true
	return c, nil
}
