package domain

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"unicode/utf8"
)

func (t *Task) Targets() []int {
	var out []int
	for _, n := range t.Candidates {
		if n > 0 && n != t.Seat && slices.Contains(t.Alive, n) && !slices.Contains(out, n) {
			out = append(out, n)
		}
	}
	return out
}
func (t *Task) CanAbstain() bool {
	if t.PK || !t.AllowAbstain {
		return false
	}
	if len(t.Targets()) == 0 {
		return true
	}
	// 弱证据仍然是证据，不能因并列或第一轮而弃权。
	for _, l := range t.History {
		if strings.TrimSpace(l.Text) != "" {
			return false
		}
	}
	return true
}
func (t *Task) Ballot(target *int) (string, error) {
	var text string
	switch {
	case target == nil && t.CanAbstain():
		text = "我弃权"
	case target != nil && slices.Contains(t.Targets(), *target):
		text = fmt.Sprintf("我投%d号", *target)
	default:
		return "", errors.New("请选择合法候选，遵守弃权条件")
	}
	if utf8.RuneCountInString(text) > t.Limit {
		return "", errors.New("票面超长")
	}
	return text, nil
}
