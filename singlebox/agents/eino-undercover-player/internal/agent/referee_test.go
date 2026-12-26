//go:build referee

package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"strings"
	"testing"

	"github.com/cloudwego/eino/schema"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/domain"
	"github.com/inclusionAI/Avernet/singlebox/agents/eino-undercover-player/internal/protocol"
)

// 只在带标签的测试加载原裁判，普通构建和运行不依赖 Python。
const script = `
import json, runpy, sys, yaml
r=runpy.run_path("../../../6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py")
stage=dict(round=1,order=[1,2,3],speeches={},votes={},counts={},renders={})
if sys.argv[1]=="true":
    stage["pk"]=dict(order=[2,3],speeches={},votes={},renders={})
seats=[dict(seat=i,kind="bot",display=f"玩家{i}",bot_uuid=f"bot-{i}",binding=f"seat{i}",
            word="自行车" if i!=3 else "摩托车",alive=True) for i in (1,2,3)]
s=dict(round=1,rounds=[stage],seats=seats,referee_uuid="referee",session_id="g:a",
       words=dict(civilian="自行车",undercover="摩托车"),human_actor_id="human")
def nodes(kind):
    return yaml.safe_load(r["render_"+kind+"_yaml"](s)[0])["runtime"]["state_machine"]["nodes"]
if len(sys.argv)==2:
    print(json.dumps({k:v["instruction"] for k,v in (nodes("speak")|nodes("vote")).items() if k in ("speak_2","vote_2","vote_start")}))
else:
    data=json.load(sys.stdin)
    assert r["parse_vote"](s,2,data["vote_2"])==(3,None)
    assert r["parse_vote"](s,2,"我投2号")[0] is None
    assert r["parse_vote"](s,2,"我弃权")[1]==("PK 禁止弃权" if "pk" in stage else "弃权")
    assert r["check_text"](s,2,data["speak_2"],25)[1] is None
    for text in data["bad"]:
        assert r["check_text"](s,2,text,25)[1] is not None
`

func TestReferee(t *testing.T) {
	for _, pk := range []bool{false, true} {
		args := []string{"-B", "-X", "utf8", "-c", script, fmt.Sprint(pk)}
		output, e := exec.Command("python", args...).CombinedOutput()
		if e != nil {
			t.Fatalf("%s", output)
		}
		var nodes map[string]string
		if json.Unmarshal(output, &nodes) != nil || len(nodes) != 3 {
			t.Fatal("render")
		}
		bad := []string{"自行车", "行车", "自己骑车去旅行", strings.Repeat("长", 26)}
		results := map[string]any{"bad": bad}
		for id, instr := range nodes {
			input := `{"round":1,"alive":["1号 甲","2号 乙","3号 丙"],"history":[{"round":1,"speeches":[{"seat":3,"text":"骑着方便"}]}]}`
			task, e := protocol.Parse("[State Machine Task]\nnode_id: "+id+"\ndisplay_name: x\n\n[Input]\n"+input+"\n\n[Upstream Outputs]\n(none)\n\n[Instruction]\n"+instr, domain.Private{})
			if e != nil || id != "vote_start" && pk != task.PK {
				t.Fatalf("%s pk=%v: %v", id, pk, e)
			}
			if id == "speak_2" {
				for _, s := range bad {
					if task.CheckText(s) == nil {
						t.Fatal("leak")
					}
				}
			}
			if id == "vote_2" {
				n := 2
				if _, err := task.Ballot(&n); err == nil {
					t.Fatal("self vote")
				}
				if pk && len(task.Targets()) != 1 {
					t.Fatal("PK candidates")
				}
			}
			g, e := New(t.Context(), fake{call: func(context.Context, []*schema.Message) (string, error) {
				if id == "vote_2" {
					return `{"target":3}`, nil
				}
				return `{"text":"我偶尔在街边见到它"}`, nil
			}})
			if e != nil {
				t.Fatal(e)
			}
			out, e := g.Answer(t.Context(), task)
			if e != nil || id == "vote_start" && out != domain.ReadyText {
				t.Fatal(id, e)
			}
			results[id] = out
		}
		data, _ := json.Marshal(results)
		cmd := exec.Command("python", append(args, "check")...)
		cmd.Stdin = strings.NewReader(string(data))
		if out, e := cmd.CombinedOutput(); e != nil {
			t.Fatalf("%v %s", e, out)
		}
	}
}
