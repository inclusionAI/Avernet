package domain

import (
	"slices"
	"testing"
)

func TestBallot(t *testing.T) {
	d := Task{Kind: Vote, Limit: 10, Private: Private{Seat: 2}, Candidates: []int{2, 4, 5}, Alive: []int{1, 2, 4}, AllowAbstain: true}
	if !slices.Equal(d.Targets(), []int{4}) {
		t.Fatal(d.Targets())
	}
	for _, n := range []int{1, 2, 5} {
		if _, err := d.Ballot(&n); err == nil {
			t.Fatal(n)
		}
	}
	if v, err := d.Ballot(nil); err != nil || v != "我弃权" {
		t.Fatal(v, err)
	}
	d.History = []Line{{Text: "有点轻"}}
	if d.CanAbstain() {
		t.Fatal("weak evidence")
	}
	d.PK = true
	n := 4
	if v, err := d.Ballot(&n); err != nil || v != "我投4号" {
		t.Fatal(v, err)
	}
	// 无合法目标时，PK 和普通票的弃权条件不同。
	d.Candidates = nil
	if _, err := d.Ballot(nil); err == nil {
		t.Fatal("PK abstention")
	}
	d.PK = false
	if !d.CanAbstain() {
		t.Fatal("no targets")
	}
	d.AllowAbstain = false
	if d.CanAbstain() {
		t.Fatal("forbidden")
	}
}
