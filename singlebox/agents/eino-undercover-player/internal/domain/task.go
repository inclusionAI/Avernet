// Package domain 只描述本次任务允许使用的材料及公开答案。
package domain

import (
	"errors"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

type Kind string

const (
	Speech    Kind = "发言"
	Vote      Kind = "投票"
	Ready     Kind = "预备"
	Eulogy    Kind = "遗言"
	ReadyText      = "投票开始，请大家投出一票，等待主持人公布结果。"
)

type Private struct {
	Seat int
	Word string
}
type Line struct {
	Round, Seat int
	PK          bool
	Text        string
}
type Task struct {
	Kind Kind
	Private
	Round, Limit             int
	PK, AllowAbstain         bool
	Alive, Candidates        []int
	History                  []Line
	Upstream, PublishedVotes string
}
type Answer struct {
	Text   string
	Target *int
}

func (t *Task) MaxChars() int {
	if t.Kind == Speech {
		return min(25, t.Limit)
	}
	return t.Limit
}

var citedSeat = regexp.MustCompile(`([0-9]+)\s*号`)
var citation = regexp.MustCompile(`[「『“"]([^「」『』“”"]{2,})[」』”"]`)

func (t *Task) CheckText(s string) error {
	if s == "" || strings.TrimSpace(s) != s || strings.ContainsAny(s, "\r\n\v\f\u0085\u2028\u2029") || utf8.RuneCountInString(s) > t.MaxChars() {
		return errors.New("只写一句非空、无换行且符合长度限制的话")
	}
	// 与原裁判一致，拆字检查不要求顺序或重复次数。
	word := []rune(t.Word)
	all := true
	for i, c := range word {
		if !strings.ContainsRune(s, c) {
			all = false
		}
		if i > 0 && strings.Contains(s, string(word[i-1:i+1])) {
			return errors.New("避免连续两字泄词")
		}
	}
	if all {
		return errors.New("避免整词或拆字泄词")
	}
	if t.Kind == Eulogy {
		seat, q := citedSeat.FindStringSubmatch(s), citation.FindStringSubmatch(s)
		if seat != nil && q != nil && strings.TrimSpace(q[1]) != "" {
			for _, line := range t.History {
				if line.Seat != t.Seat && strconv.Itoa(line.Seat) == seat[1] && strings.Contains(line.Text, q[1]) {
					return nil
				}
			}
		}
		return errors.New("指出怀疑的他人座位，用「」引用该座位至少两字原话")
	}
	return nil
}
