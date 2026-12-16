import importlib
import json
import pathlib
import sys

S = pathlib.Path(__file__).parent.parent / "skills" / "closer" / "scripts"
SAMPLES = pathlib.Path(__file__).parent.parent / "skills" / "closer" / "samples"
sys.path.insert(0, str(S))
closer = importlib.import_module("closer")
engine = importlib.import_module("engine")


def test_reminder_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(closer, "STORE", str(tmp_path / "r.json"))
    fired = []
    monkeypatch.setattr(closer, "notify", fired.append)
    closer.save([{"id": "1", "due": 0, "msg": "hi", "open": None}])
    closer.main(["check"])
    assert fired == ["hi"] and closer.load() == []
    assert closer.seconds("25m") == 1500 and closer.seconds("10d") == 864000


def test_brief_escapes_html():
    assert "<script>" not in closer.brief_html({"title": "<script>", "A": ["<b>"]})


def test_install_and_uninstall_skill(tmp_path):
    res = closer.install_skill(["all"], install_bin=True, home_override=str(tmp_path))
    assert len(res) == 4
    assert (tmp_path / ".claude/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".codex/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".gemini/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".local/bin/closer").is_symlink()
    rem = closer.install_skill(["all"], install_bin=True, uninstall=True, home_override=str(tmp_path))
    assert len(rem) == 4
    assert not (tmp_path / ".claude/skills/closer").exists()


def test_extract_json_handles_think_and_fences():
    raw = '<think>internal reasoning</think>\n```json\n{"overall_score": 88, "ok": true}\n```'
    assert engine.extract_json(raw) == {"overall_score": 88, "ok": True}


def test_load_transcript_json_and_text(tmp_path):
    meta = engine.load_transcript(str(SAMPLES / "transcripts" / "sample_won_20k.json"))
    assert meta["outcome"] == "won" and meta["price"] == 22500
    assert "Marcus" in meta["text"]

    txt = tmp_path / "call.txt"
    txt.write_text("Rep: Hi\nProspect: Hello\n", encoding="utf-8")
    meta2 = engine.load_transcript(str(txt))
    assert meta2["call_id"] == "call" and "Rep: Hi" in meta2["text"]


def test_teardown_batch_and_html(tmp_path):
    def fake_llm(messages, temperature=0.2, max_tokens=900, json_mode=False):
        user = messages[-1]["content"]
        is_lost = "sample_lost_15k" in user
        return json.dumps({
            "scores": {k: (3 if is_lost else 9) for k in engine.RUBRIC_KEYS},
            "overall_score": 32 if is_lost else 91,
            "regret_risk": 0.7 if is_lost else 0.1,
            "deal_diagnosis": "Premature pitch and spouse pushback." if is_lost else "Strong discovery and clean ROI framing.",
            "turning_points": [{"quote": "fast-action bonus", "impact": "negative", "why": "Fake urgency", "better_line": "Let's review this with your husband."}],
            "objections_detected": [{"type": "spouse", "quote": "talking to my husband", "handled": not is_lost}],
            "coaching_drills": ["Ask decision mechanics before price."],
            "followup_draft": "Hi, quick recap of our call.",
        })

    report = engine.teardown_batch(str(SAMPLES / "transcripts"), llm_fn=fake_llm)
    assert report["count"] == 3
    assert report["won_avg"] > report["lost_avg"]
    assert report["missed_objections"][0][0] == "spouse"
    html_out = engine.teardown_html(report)
    assert "Closer Call Teardown" in html_out and "sample_lost_15k" in html_out


def test_extract_personas(tmp_path):
    def fake_llm(messages, temperature=0.2, max_tokens=900, json_mode=False):
        return json.dumps({
            "id": "extracted_buyer",
            "name": "Alex",
            "location": "Toronto, Canada",
            "current_role": "QA Lead ($115k)",
            "target_role": "Backend Eng ($165k)",
            "package_fit": "Gold Flagship ($22.5k DE / $30k DE+AI)",
            "weekly_hours": 10,
            "financial_state": "$20k savings",
            "decision_makers": "Joint with spouse",
            "hidden_doubts": ["Tight market"],
            "buying_trigger": "Clear ROI math",
            "tone": "Analytical",
        })

    out_file = tmp_path / "personas.json"
    personas = engine.extract_personas(str(SAMPLES / "transcripts" / "sample_won_20k.json"), llm_fn=fake_llm, out_path=str(out_file))
    assert len(personas) == 1 and out_file.exists()


def test_text_to_text_arena_and_html():
    personas = json.loads((SAMPLES / "personas.json").read_text(encoding="utf-8"))[:2]
    turn_counter = {"n": 0}

    def fake_llm(messages, temperature=0.3, max_tokens=900, json_mode=False):
        sys_msg = messages[0]["content"]
        if "VP of High-Ticket Sales" in sys_msg:
            is_pushy = "pushy" in messages[-1]["content"]
            return json.dumps({
                "scores": {k: (4 if is_pushy else 9) for k in engine.RUBRIC_KEYS},
                "overall_score": 40 if is_pushy else 88,
                "regret_risk": 0.65 if is_pushy else 0.12,
                "deal_diagnosis": "Pushy tactics triggered walk away." if is_pushy else "Consultative ROI math earned commitment.",
                "turning_points": [],
                "objections_detected": [],
                "coaching_drills": [],
                "followup_draft": "Recap.",
            })
        if "roleplaying a realistic prospective buyer" in sys_msg:
            turn_counter["n"] += 1
            rep_last = messages[-1]["content"].lower()
            if "today only" in rep_last:
                return json.dumps({"reply": "Too pushy, I'm out.", "status": "walk_away", "price_agreed": 0, "internal_thought": "Fake urgency."})
            if turn_counter["n"] % 2 == 0:
                return json.dumps({"reply": "That ROI math makes sense, let's enroll in Gold Flagship at $22.5k.", "status": "buy", "price_agreed": 22500, "internal_thought": "Clear value."})
            return json.dumps({"reply": "How is this different from learning free on YouTube?", "status": "continue", "price_agreed": 0, "internal_thought": "Testing DIY."})
        # Seller
        if "today only" in sys_msg.lower():
            return "Sign today only for a fast-action discount!"
        return "You can learn concepts free, but Gold Flagship at $22.5k gives you unlimited 1:1 SME reviews and Job Apply to cut 6 months of lost comp."

    results = engine.run_arena(
        [("consultative.md", "Use peer discovery and honest ROI math."), ("pushy.md", "Push today only discounts.")],
        personas,
        max_turns=3,
        seller_llm=fake_llm,
        buyer_llm=fake_llm,
        judge_llm=fake_llm,
    )
    assert results[0]["playbook"] == "consultative.md"
    assert results[0]["avg_score"] > results[1]["avg_score"]
    assert results[0]["est_kept_revenue"] > results[1]["est_kept_revenue"]
    html_out = engine.arena_html(results)
    assert "Closer Playbook Arena" in html_out and "consultative.md" in html_out
