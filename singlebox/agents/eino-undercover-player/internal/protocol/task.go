// Package protocol translates BCN V3 requests to player tasks.
package protocol

import (
	"encoding/json"
	"errors"
	"regexp"
	"strconv"
	"strings"

	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
)

type Frame struct {
	Type, ID, Method string
	OK               bool
	Params           struct {
		Session   string `json:"session_key"`
		Canonical string `json:"bcs_session_id"`
		RunID     string `json:"run_id"`
		Timeout   *int64 `json:"timeout_ms"`
		Message   struct{ Content json.RawMessage }
	}
}

var invalid = errors.New("invalid player task")

func (f *Frame) Text() (string, error) {
	raw := f.Params.Message.Content
	var s string
	if json.Unmarshal(raw, &s) == nil && s != "" {
		return s, nil
	}
	var blocks []struct{ Type, Text string }
	if json.Unmarshal(raw, &blocks) != nil {
		return "", invalid
	}
	var texts []string
	for _, b := range blocks {
		if b.Type == "text" {
			texts = append(texts, b.Text)
		}
	}
	if len(texts) == 0 {
		return "", invalid
	}
	return strings.Join(texts, "\n"), nil
}

type input struct {
	Round   int
	Alive   []string
	History []struct {
		Round    int
		Stage    string
		Speeches []struct {
			Seat int
			Text string
		}
	}
	VoteHistory json.RawMessage
}

var (
	sender     = regexp.MustCompile(`^\[from:[^\]\r\n]+\][ \t]?`)
	header     = regexp.MustCompile(`^\[State Machine Task\]\nnode_id: (speak_[0-9]+|vote_[0-9]+|vote_start)(?:\ndisplay_name: [^\n]*)?$`)
	speech     = regexp.MustCompile(`^你是\s*(\d+)\s*号，你的词是【([^】\n]+)】。第\s*(\d+)\s*轮(PK\s*)?发言。`)
	vote       = regexp.MustCompile(`^第\s*(\d+)\s*轮(PK\s*)?投票。([^\n]*)\n你是\s*(\d+)\s*号，词是【([^】\n]+)】。[^\n]*\n可以投[：:]((?:\d+号、)*\d+号|)[；;]`)
	limit      = regexp.MustCompile(`不超过\s*(\d+)\s*(?:个)?字`)
	seat       = regexp.MustCompile(`^([0-9]+)号`)
	eliminated = regexp.MustCompile(`^你在第\s*(\d+)\s*轮被投出局了。`)
	quote      = regexp.MustCompile(`(?m)^第(\d+)轮( PK)? (\d+)号 [^\n]*?：「([^\n]*)」$`)
)

func number(s string) int {
	n, err := strconv.Atoi(s)
	if err != nil {
		return 0
	}
	return n
}

func Parse(text string, previous domain.Private) (*domain.Task, error) {
	text = strings.ReplaceAll(text, "\r\n", "\n")
	if strings.HasPrefix(text, "[BCS Group Context]\n") {
		_, body, ok := strings.Cut(text, "\n\n[消息内容]\n")
		if !ok {
			return nil, invalid
		}
		text = body
	}
	text = sender.ReplaceAllString(text, "")
	if match := eliminated.FindStringSubmatch(text); match != nil {
		return eulogy(text, number(match[1]), previous)
	}
	head, body, ok := strings.Cut(text, "\n\n[Input]\n")
	h := header.FindStringSubmatch(head)
	if !ok || h == nil {
		return nil, invalid
	}
	// JSON 内和上游引用里的伪标题都不拥有指令权限。
	var data *input
	dec := json.NewDecoder(strings.NewReader(body))
	if dec.Decode(&data) != nil || data == nil {
		return nil, invalid
	}
	tail, ok := strings.CutPrefix(body[dec.InputOffset():], "\n\n[Upstream Outputs]\n")
	const marker = "\n\n[Instruction]\n"
	idx := strings.LastIndex(tail, marker)
	if !ok || idx < 0 {
		return nil, invalid
	}
	instr := tail[idx+len(marker):]
	if h[1] == "vote_start" {
		if !strings.HasPrefix(instr, "【投票预备确认】") || !strings.Contains(instr, domain.ReadyText) {
			return nil, invalid
		}
		return &domain.Task{Kind: domain.Ready}, nil
	}
	t := &domain.Task{}
	if m := speech.FindStringSubmatch(instr); m != nil && h[1] == "speak_"+m[1] {
		t.Kind, t.Seat, t.Word, t.Round, t.PK = domain.Speech, number(m[1]), m[2], number(m[3]), m[4] != ""
		t.Upstream = strings.TrimSpace(tail[:idx])
		if t.PK {
			t.PublishedVotes = string(data.VoteHistory)
		}
	} else if m := vote.FindStringSubmatch(instr); m != nil && h[1] == "vote_"+m[4] {
		t.Kind, t.Seat, t.Word, t.Round, t.PK = domain.Vote, number(m[4]), m[5], number(m[1]), m[2] != ""
		t.AllowAbstain = !t.PK && strings.Contains(m[3], "我弃权") && !strings.Contains(m[3], "禁止弃权") && !strings.Contains(m[3], "不能弃权")
		if data.Alive == nil || data.History == nil {
			return nil, invalid
		}
		for _, entry := range data.Alive {
			n := seat.FindStringSubmatch(entry)
			if n == nil || number(n[1]) == 0 {
				return nil, invalid
			}
			t.Alive = append(t.Alive, number(n[1]))
		}
		if m[6] != "" {
			for _, v := range strings.Split(m[6], "、") {
				n := number(strings.TrimSuffix(v, "号"))
				if n == 0 {
					return nil, invalid
				}
				t.Candidates = append(t.Candidates, n)
			}
		}
	} else {
		return nil, invalid
	}
	l := limit.FindStringSubmatch(instr)
	if l == nil || t.Seat == 0 || strings.TrimSpace(t.Word) == "" || t.Round == 0 || data.Round != 0 && t.Round != data.Round {
		return nil, invalid
	}
	t.Limit = number(l[1])
	if t.Limit == 0 {
		return nil, invalid
	}
	for _, r := range data.History {
		if r.Round <= 0 || r.Speeches == nil {
			return nil, invalid
		}
		for _, sp := range r.Speeches {
			if sp.Seat <= 0 {
				return nil, invalid
			}
			t.History = append(t.History, domain.Line{Round: r.Round, PK: r.Stage == "pk", Seat: sp.Seat, Text: sp.Text})
		}
	}
	if t.Kind == domain.Vote && len(t.Targets()) == 0 && !t.CanAbstain() {
		return nil, invalid
	}
	return t, nil
}

func eulogy(text string, round int, p domain.Private) (*domain.Task, error) {
	idx := strings.LastIndex(text, "\n\n请说一句遗言，")
	if idx < 0 || round == 0 || p.Seat <= 0 || p.Word == "" {
		return nil, invalid
	}
	m := limit.FindStringSubmatch(text[idx:])
	if m == nil || number(m[1]) == 0 {
		return nil, invalid
	}
	t := &domain.Task{Kind: domain.Eulogy, Private: p, Round: round, Limit: number(m[1])}
	// 主持人给出的例句不能成为可引用的证据。
	for _, q := range quote.FindAllStringSubmatch(text[:idx], -1) {
		t.History = append(t.History, domain.Line{Round: number(q[1]), PK: q[2] != "", Seat: number(q[3]), Text: q[4]})
	}
	if len(t.History) == 0 {
		return nil, invalid
	}
	return t, nil
}
