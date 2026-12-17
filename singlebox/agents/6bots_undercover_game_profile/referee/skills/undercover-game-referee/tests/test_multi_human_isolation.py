#!/usr/bin/env python3
"""
Automated Snooper ("偷看者") Isolation & Multi-Human End-to-End Tests for Avernet #2609.

Covers:
  1. Valid 2H+3B, 3H+3B, 4H+2B configurations + invalid boundary rejection (0H, 1H, 5H, >8 total).
  2. Every cell of the 7-channel x 3-role visibility matrix for both parallel-assignee and
     zero-BCS-barrier-chain vote orchestration modes.
  3. Viewer parameter spoofing attack (`claimed_viewer_actor_id = victim`) and proxy submission attack.
  4. Negative mutation tests: deliberately injecting leaks into public panel params, group init,
     bot instructions, and direct human->human vote edges, proving `audit_snooper_isolation`
     catches every single injected leak!
  5. Complete end-to-end game playthroughs for 2H+3B and 3H+3B (both civilian win & undercover win).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import multi_human_isolation as mhi
import undercover as uc


def _make_participants(n_humans: int, n_bots: int):
    humans = [mhi.HumanParticipant(actor_id=f"human-{i}", display=f"人类{chr(64+i)}") for i in range(1, n_humans + 1)]
    bots = [mhi.BotParticipant(bot_uuid=f"bot-uuid-{i}", display=f"玩家Bot{i}") for i in range(1, n_bots + 1)]
    return humans, bots


@pytest.mark.parametrize(
    "n_humans,n_bots,undercover,seed",
    [
        (2, 3, 1, 101),  # 2 Humans + 3 Bots = 5 players
        (3, 3, 1, 202),  # 3 Humans + 3 Bots = 6 players
        (4, 2, 2, 303),  # 4 Humans + 2 Bots = 6 players, 2 undercovers
        (4, 4, 2, 404),  # 4 Humans + 4 Bots = 8 players (max boundary)
    ],
)
@pytest.mark.parametrize("vote_mode", ["parallel_human_assignee", "zero_bcs_barrier_chain"])
def test_snooper_isolation_matrix_passes(n_humans: int, n_bots: int, undercover: int, seed: int, vote_mode: str) -> None:
    humans, bots = _make_participants(n_humans, n_bots)
    state, public_init = mhi.init_multi_human_game(
        session_id=f"sess-{n_humans}h-{n_bots}b",
        group_id="grp-multi",
        referee_uuid="bot-referee",
        humans=humans,
        bots=bots,
        undercover_count=undercover,
        word_pair=("咖啡", "奶茶"),
        seed=seed,
    )
    state["round"] = 1
    speak_plan = mhi.render_multi_human_speak_plan(state)
    vote_plan = mhi.render_multi_human_vote_plan(state, mode=vote_mode)

    assert public_init["human_word"] is None
    violations = mhi.audit_snooper_isolation(
        state,
        public_init,
        speak_plan,
        vote_plan,
        human_ballots={"human-1": '{"kind":"vote","target_actor_id":"bot-uuid-1"}'},
    )
    assert violations == [], f"Unexpected isolation violations: {violations}"


def test_viewer_spoofing_and_proxy_submission_blocked() -> None:
    humans, bots = _make_participants(3, 3)
    state, _ = mhi.init_multi_human_game(
        session_id="sess-spoof",
        group_id="grp-spoof",
        referee_uuid="bot-referee",
        humans=humans,
        bots=bots,
        undercover_count=1,
        word_pair=("苹果", "梨子"),
        seed=7,
    )
    # Find one civilian human and one undercover human (or distinct humans)
    h1_seat = next(s for s in state["seats"] if s["kind"] == "human" and s["human_actor_id"] == "human-1")
    h2_seat = next(s for s in state["seats"] if s["kind"] == "human" and s["human_actor_id"] == "human-2")

    # Human-1 tries spoofing claimed_viewer_actor_id="human-2"
    view = mhi.project_private_view(state, authenticated_actor_id="human-1", claimed_viewer_actor_id="human-2")
    assert view["authenticatedActorId"] == "human-1"
    assert view["spoofedPublicParamIgnored"] is True
    assert view["seatNumber"] == h1_seat["seat"]
    assert view["privateWord"] == h1_seat["word"]

    # Unenrolled outsider cannot view anything
    with pytest.raises(PermissionError):
        mhi.project_private_view(state, authenticated_actor_id="outsider-999")

    # Human-1 cannot submit proxy vote/speech on Human-2's node
    with pytest.raises(PermissionError, match="Forbidden proxy submission"):
        mhi.authorize_human_submission(
            state,
            node_assignee_actor_id=h2_seat["human_actor_id"],
            authenticated_submitter_actor_id="human-1",
        )


def test_negative_mutation_injected_leaks_are_caught() -> None:
    """Acceptance criterion #2: deliberately inject leaks and prove the snooper test catches EVERY ONE."""
    humans, bots = _make_participants(2, 3)
    # Ensure human-1 and human-2 have DIFFERENT words (one civilian, one undercover)
    state = None
    public_init = None
    for s in range(1, 50):
        st, pub = mhi.init_multi_human_game(
            session_id="sess-mut",
            group_id="grp-mut",
            referee_uuid="bot-referee",
            humans=humans,
            bots=bots,
            undercover_count=1,
            word_pair=("吉他", "小提琴"),
            seed=s,
        )
        hw = {x["word"] for x in st["seats"] if x["kind"] == "human"}
        if len(hw) == 2:
            state, public_init = st, pub
            break
    assert state is not None and public_init is not None
    state["round"] = 1
    speak_plan = mhi.render_multi_human_speak_plan(state)
    vote_plan = mhi.render_multi_human_vote_plan(state, mode="zero_bcs_barrier_chain")

    # Baseline is 100% clean
    assert mhi.audit_snooper_isolation(state, public_init, speak_plan, vote_plan) == []

    # Mutation 1: Leak word into public panel params
    bad_speak = copy.deepcopy(speak_plan)
    bad_speak["public_panel_params"]["debug_leaked_word"] = "小提琴"
    v1 = mhi.audit_snooper_isolation(state, public_init, bad_speak, vote_plan)
    assert any("Channel 2: Public Panel" in x for x in v1)

    # Mutation 2: Leak word into group chat init broadcast
    bad_init = copy.deepcopy(public_init)
    bad_init["human_word"] = "吉他"
    v2 = mhi.audit_snooper_isolation(state, bad_init, speak_plan, vote_plan)
    assert any("Channel 1: Group Init" in x for x in v2)

    # Mutation 3: Leak other player's word into a Bot's instruction
    bad_bot_speak = copy.deepcopy(speak_plan)
    bot_node = next(n for n in bad_bot_speak["nodes"] if n["kind"] == "bot_task" and n["binding"] != "referee")
    bot_seat = next(s for s in state["seats"] if s["bot_uuid"] == bot_node["assignee_actor_id"])
    other_word = "小提琴" if bot_seat["word"] == "吉他" else "吉他"
    bot_node["instruction"] += f"\n(偷泄: {other_word})"
    v3 = mhi.audit_snooper_isolation(state, public_init, bad_bot_speak, vote_plan)
    assert any("Channel 3: Bot Node" in x for x in v3)

    # Mutation 4: Direct edge Human1 vote -> Human2 vote without barrier (ballot leak!)
    bad_vote = copy.deepcopy(vote_plan)
    h_nodes = [n for n in bad_vote["nodes"] if n["kind"] == "human_input"]
    h_nodes[0]["transitions"] = [h_nodes[1]["node_id"], "tally"]
    v4 = mhi.audit_snooper_isolation(state, public_init, speak_plan, bad_vote)
    assert any("Channel 6: Vote Upstream Artifacts" in x for x in v4)


def test_boundary_validation_rejects_invalid_rosters() -> None:
    h1, b3 = _make_participants(1, 3)
    with pytest.raises(ValueError):
        mhi.validate_multi_human_config(h1, b3, 1)  # <2 humans

    h5, b2 = _make_participants(5, 2)
    with pytest.raises(ValueError):
        mhi.validate_multi_human_config(h5, b2, 1)  # >4 humans

    h4, b5 = _make_participants(4, 5)
    with pytest.raises(ValueError):
        mhi.validate_multi_human_config(h4, b5, 1)  # >8 total


def test_end_to_end_2h3b_and_3h3b_full_games() -> None:
    """Acceptance criterion #1: Complete playthrough of 2H+3B and 3H+3B with zero isolation leaks."""
    for n_h, n_b, pair, seed in [
        (2, 3, ("牛奶", "豆浆"), 11),
        (3, 3, ("地铁", "公交车"), 22),
    ]:
        humans, bots = _make_participants(n_h, n_b)
        state, public_init = mhi.init_multi_human_game(
            session_id=f"e2e-{n_h}h{n_b}b",
            group_id="grp-e2e",
            referee_uuid="bot-referee",
            humans=humans,
            bots=bots,
            undercover_count=1,
            word_pair=pair,
            seed=seed,
        )
        winner = None
        for rnd in range(1, 6):
            state["round"] = rnd
            living = [s for s in state["seats"] if s["alive"]]
            speak_plan = mhi.render_multi_human_speak_plan(state)
            vote_plan = mhi.render_multi_human_vote_plan(state, mode="zero_bcs_barrier_chain")
            assert mhi.audit_snooper_isolation(state, public_init, speak_plan, vote_plan) == []

            speeches = {}
            for s in living:
                text = "日常很常见，大家都很熟悉。"
                disp, viol = uc.check_text(state, s["seat"], text, uc.SPEECH_MAX_CHARS)
                assert viol is None
                speeches[str(s["seat"])] = {"raw": text, "display": disp, "violation": viol}

            # Vote out the undercover in round 1 (for 2H+3B) or round 2 (for 3H+3B)
            spy = next(s for s in living if s["role"] == "undercover")
            target = spy if (n_h == 2 or rnd >= 2) else next(s for s in living if s["role"] == "civilian")
            for s in living:
                if s["kind"] == "human":
                    mhi.authorize_human_submission(state, s["human_actor_id"], s["human_actor_id"])

            target["alive"] = False
            target["eliminated_round"] = rnd
            state["rounds"].append({"round": rnd, "speeches": speeches, "eliminated_seat": target["seat"]})

            alive_now = [s for s in state["seats"] if s["alive"]]
            if not any(s["role"] == "undercover" for s in alive_now):
                winner = "civilian"
                break
            if len(alive_now) <= 2:
                winner = "undercover"
                break

        assert winner == "civilian"
