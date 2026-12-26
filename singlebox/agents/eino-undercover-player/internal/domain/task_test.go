package domain

import (
	"strings"
	"testing"
)

func TestSpeech(t *testing.T) {
	d := Task{Kind: Speech, Private: Private{2, "自行车"}}
	for _, c := range []struct {
		s  string
		n  int
		ok bool
	}{
		{strings.Repeat("雪", 25), 25, true}, {strings.Repeat("雪", 26), 27, false}, {"冬天", 1, false},
		{"自行车", 25, false}, {"行车", 25, false}, {"车自己行", 25, false}, {"自然", 25, true},
		{"一段。另一段。", 25, false},
		{" ", 25, false}, {"上\n下", 25, false}, {"多\u2028行", 25, false}, {"", 25, false},
	} {
		d.Limit = c.n
		if (d.CheckText(c.s) == nil) != c.ok {
			t.Error(c)
		}
	}
}
func TestEulogy(t *testing.T) {
	d := Task{Kind: Eulogy, Limit: 35, Private: Private{2, "自行车"}, History: []Line{{Seat: 3, Text: "十分轻便"}}}
	s := "怀疑3号「轻便」" + strings.Repeat("啊", 27)
	if err := d.CheckText(s); err != nil {
		t.Fatal(err)
	}
	// 引用一段真话不能使另一段编造的内容通过。
	for _, bad := range []string{s + "啊", "怀疑4号「轻便」", "怀疑3号「编造」", "怀疑3号「轻便」行车", "怀疑3号「轻便」和「虚构」"} {
		if d.CheckText(bad) == nil {
			t.Fatal(bad)
		}
	}
}
