package config

import (
	"strings"
	"testing"
	"time"
)

func validEnv() map[string]string {
	return map[string]string{
		"PLAYER_NAME":           "测试玩家",
		"PLAYER_BCS_WS_URL":     "ws://127.0.0.1:21000/ws/bot",
		"PLAYER_BCS_API_URL":    "http://127.0.0.1:21000",
		"PLAYER_STATE_FILE":     ".state/identity.json",
		"PLAYER_MODEL":          "test-model",
		"PLAYER_MODEL_BASE_URL": "http://127.0.0.1:9000/v1",
		"PLAYER_MODEL_API_KEY":  "local=test",
		"PLAYER_TIMEOUT":        "60s",
		"PATH":                  "unrelated",
	}
}

func environ(values map[string]string) []string {
	env := make([]string, 0, len(values))
	for k, v := range values {
		env = append(env, k+"="+v)
	}
	return env
}

func TestLoad(t *testing.T) {
	env := validEnv()
	cfg, err := Load(environ(env))
	if err != nil {
		t.Fatal("valid environment rejected")
	}
	if cfg.Name != env["PLAYER_NAME"] || cfg.StateFile != env["PLAYER_STATE_FILE"] ||
		cfg.BCSWSURL != env["PLAYER_BCS_WS_URL"] || cfg.BCSAPIURL != env["PLAYER_BCS_API_URL"] ||
		cfg.Model != env["PLAYER_MODEL"] || cfg.ModelBaseURL != env["PLAYER_MODEL_BASE_URL"] ||
		cfg.APIKey != env["PLAYER_MODEL_API_KEY"] || cfg.Timeout != time.Minute {
		t.Fatal("configuration values were not preserved")
	}

	env["PLAYER_BCS_WS_URL"] = "wss://localhost/ws/bot"
	env["PLAYER_BCS_API_URL"] = "https://localhost:443"
	env["PLAYER_TIMEOUT"] = "250ms"
	if cfg, err := Load(environ(env)); err != nil || cfg.Timeout != 250*time.Millisecond {
		t.Fatal("equivalent secure endpoints or positive duration rejected")
	}
}

func TestParseEndpoint(t *testing.T) {
	// 空查询和空片段也带有分隔符，不能只检查解析后的参数值。
	const base = "https://localhost:65535/v1"
	if u, err := parseEndpoint("PLAYER_MODEL_BASE_URL", base); err != nil || u.String() != base {
		t.Fatal("valid endpoint at the port limit rejected or changed")
	}
	for _, raw := range []string{base + "?", base + "#", "https://localhost:65536/v1", "https://localhost:private-marker/v1"} {
		if _, err := parseEndpoint("PLAYER_MODEL_BASE_URL", raw); err == nil || strings.Contains(err.Error(), "private-marker") {
			t.Error("invalid endpoint must produce a sanitized error")
		}
	}
}

func TestBCSEndpointPair(t *testing.T) {
	// 省略默认端口不改变服务地址，路径中的编码斜杠却可能改变服务端路由。
	for _, tc := range []struct {
		name, ws, api string
		valid         bool
	}{
		{"default HTTP port", "ws://LOCALHOST:80/ws/bot", "http://localhost/", true},
		{"IPv6", "wss://[::1]:443/ws/bot", "https://[::1]", true},
		{"nondefault port", "ws://localhost/ws/bot", "http://localhost:8080", false},
		{"wrong API scheme", "ws://localhost/ws/bot", "ws://localhost", false},
		{"escaped separator", "ws://localhost/ws%2Fbot", "http://localhost", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			env := validEnv()
			env["PLAYER_BCS_WS_URL"] = tc.ws
			env["PLAYER_BCS_API_URL"] = tc.api
			if _, err := Load(environ(env)); (err == nil) != tc.valid {
				t.Errorf("expected valid=%t, got valid=%t", tc.valid, err == nil)
			}
		})
	}
}

func TestRequiredSettings(t *testing.T) {
	for key := range validEnv() {
		if !strings.HasPrefix(key, "PLAYER_") {
			continue
		}
		t.Run(key, func(t *testing.T) {
			env := validEnv()
			delete(env, key)
			if _, err := Load(environ(env)); err == nil {
				t.Error("accepted missing setting")
			}
			for _, value := range []string{"", " \t "} {
				env[key] = value
				if _, err := Load(environ(env)); err == nil {
					t.Error("accepted blank setting")
				}
			}
		})
	}
}

func TestInvalidSettings(t *testing.T) {
	for _, tc := range []struct{ name, key, value string }{
		{"unknown", "PLAYER_TIMOUT", "60s"},
		{"no unit", "PLAYER_TIMEOUT", "60"},
		{"zero", "PLAYER_TIMEOUT", "0s"},
		{"negative", "PLAYER_TIMEOUT", "-1s"},
		{"overflow", "PLAYER_TIMEOUT", "999999999999h"},
		{"bad duration", "PLAYER_TIMEOUT", "private-marker"},
		{"different host", "PLAYER_BCS_WS_URL", "ws://localhost:21000/ws/bot"},
		{"different port", "PLAYER_BCS_API_URL", "http://127.0.0.1:21001"},
		{"mixed security", "PLAYER_BCS_API_URL", "https://127.0.0.1:21000"},
		{"wrong scheme", "PLAYER_BCS_WS_URL", "http://127.0.0.1:21000/ws/bot"},
		{"wrong path", "PLAYER_BCS_WS_URL", "ws://127.0.0.1:21000/ws"},
		{"not root", "PLAYER_BCS_API_URL", "http://127.0.0.1:21000/bots/onboard"},
		{"query", "PLAYER_BCS_WS_URL", "ws://127.0.0.1:21000/ws/bot?token=private-marker"},
		{"fragment", "PLAYER_BCS_API_URL", "http://127.0.0.1:21000#private-marker"},
		{"credentials", "PLAYER_MODEL_BASE_URL", "http://u:private-marker@localhost/v1"},
		{"invalid URL", "PLAYER_MODEL_BASE_URL", "http://localhost:private-marker/v1"},
		{"empty port", "PLAYER_MODEL_BASE_URL", "http://localhost:/v1"},
		{"zero port", "PLAYER_MODEL_BASE_URL", "http://localhost:0/v1"},
		{"port overflow", "PLAYER_MODEL_BASE_URL", "http://localhost:65536/v1"},
		{"missing host", "PLAYER_MODEL_BASE_URL", "http:///v1"},
		{"non HTTP", "PLAYER_MODEL_BASE_URL", "ws://localhost/v1"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			env := validEnv()
			env[tc.key] = tc.value
			_, err := Load(environ(env))
			if err == nil {
				t.Fatal("invalid configuration accepted")
			}
			if strings.Contains(err.Error(), env["PLAYER_MODEL_API_KEY"]) ||
				strings.Contains(err.Error(), "private-marker") {
				t.Fatal("error includes sensitive input")
			}
		})
	}
}
