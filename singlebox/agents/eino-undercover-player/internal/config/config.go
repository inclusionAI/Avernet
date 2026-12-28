package config

import (
	"fmt"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type Config struct {
	Name         string
	BCSWSURL     string
	BCSAPIURL    string
	StateFile    string
	Model        string
	ModelBaseURL string
	APIKey       string
	Timeout      time.Duration
}

func Load(environ []string) (Config, error) {
	var cfg Config
	var timeout string

	fields := map[string]*string{
		"PLAYER_NAME":           &cfg.Name,
		"PLAYER_BCS_WS_URL":     &cfg.BCSWSURL,
		"PLAYER_BCS_API_URL":    &cfg.BCSAPIURL,
		"PLAYER_STATE_FILE":     &cfg.StateFile,
		"PLAYER_MODEL":          &cfg.Model,
		"PLAYER_MODEL_BASE_URL": &cfg.ModelBaseURL,
		"PLAYER_MODEL_API_KEY":  &cfg.APIKey,
		"PLAYER_TIMEOUT":        &timeout,
	}

	for _, item := range environ {
		key, value, _ := strings.Cut(item, "=")
		if !strings.HasPrefix(key, "PLAYER_") {
			continue
		}

		target, ok := fields[key]
		if !ok {
			return Config{}, fmt.Errorf("unknown setting: %s", key)
		}
		*target = value
	}

	for key, value := range fields {
		if strings.TrimSpace(*value) == "" {
			return Config{}, fmt.Errorf("missing setting: %s", key)
		}
	}

	duration, err := time.ParseDuration(timeout)
	if err != nil || duration <= 0 {
		return Config{}, fmt.Errorf("invalid PLAYER_TIMEOUT")
	}
	cfg.Timeout = duration

	if err := validateEndpoints(cfg); err != nil {
		return Config{}, err
	}
	cfg.BCSAPIURL = strings.TrimSuffix(cfg.BCSAPIURL, "/")
	return cfg, nil
}

func validateEndpoints(cfg Config) error {
	ws, err := parseEndpoint("PLAYER_BCS_WS_URL", cfg.BCSWSURL)
	if err != nil {
		return err
	}
	api, err := parseEndpoint("PLAYER_BCS_API_URL", cfg.BCSAPIURL)
	if err != nil {
		return err
	}
	model, err := parseEndpoint("PLAYER_MODEL_BASE_URL", cfg.ModelBaseURL)
	if err != nil {
		return err
	}
	if model.Scheme != "http" && model.Scheme != "https" {
		return fmt.Errorf("invalid PLAYER_MODEL_BASE_URL scheme")
	}
	// 避免将编码的斜杠当作服务端路由分隔符。
	if ws.EscapedPath() != "/ws/bot" || (api.EscapedPath() != "" && api.EscapedPath() != "/") {
		return fmt.Errorf("invalid BCS path")
	}
	var port string
	switch {
	case ws.Scheme == "ws" && api.Scheme == "http":
		port = "80"
	case ws.Scheme == "wss" && api.Scheme == "https":
		port = "443"
	default:
		return fmt.Errorf("incompatible BCS schemes")
	}
	// 显式默认端口与省略端口等价。
	wp, ap := ws.Port(), api.Port()
	if wp == "" {
		wp = port
	}
	if ap == "" {
		ap = port
	}
	if !strings.EqualFold(ws.Hostname(), api.Hostname()) || wp != ap {
		return fmt.Errorf("BCS endpoints do not match")
	}
	return nil
}

func parseEndpoint(key, raw string) (*url.URL, error) {
	u, err := url.Parse(raw)

	// 检查 URL 格式和主机名
	if err != nil || u.Hostname() == "" {
		return nil, fmt.Errorf("invalid URL: %s", key)
	}

	// 检查是否写了冒号却没有填写端口
	if strings.HasSuffix(u.Host, ":") {
		return nil, fmt.Errorf("empty port: %s", key)
	}

	// 检查端口数值是否合法
	if port := u.Port(); port != "" {
		n, err := strconv.ParseUint(port, 10, 16)
		if err != nil || n == 0 {
			return nil, fmt.Errorf("invalid port: %s", key)
		}
	}

	// 检查禁止出现的 URL 组成部分
	if u.User != nil || u.RawQuery != "" ||
		u.ForceQuery || strings.Contains(raw, "#") {
		return nil, fmt.Errorf("forbidden URL components: %s", key)
	}

	return u, nil
}
