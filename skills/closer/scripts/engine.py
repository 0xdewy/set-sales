#!/usr/bin/env python3
"""Closer Core Engine — Call Teardown, Persona Mining, Text-to-Text Arena, Roleplay.
Python 3.9+ standard library only. Works with any OpenAI-compatible API or local Ollama.
"""
import concurrent.futures
import html
import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_LLM_URL = os.environ.get("CLOSER_LLM_URL", "http://127.0.0.1:11434/v1")
DEFAULT_LLM_MODEL = os.environ.get("CLOSER_LLM_MODEL", "qwen2.5-coder:3b")

RUBRIC_KEYS = (
    "frame_and_rapport",
    "discovery_depth",
    "decision_mechanics",
    "tailored_pitch",
    "objection_handling",
    "integrity_and_fit",
    "close_and_next_step",
)

RUBRIC_LABELS = {
    "frame_and_rapport": "Frame & Peer Rapport",
    "discovery_depth": "Discovery & Cost of Inaction",
    "decision_mechanics": "Decision Mechanics (Budget/Spouse/Hours)",
    "tailored_pitch": "Tailored Tier Pitch",
    "objection_handling": "Objection Resolution",
    "integrity_and_fit": "Integrity & Refund Protection",
    "close_and_next_step": "Close / Clear Next Step",
}


# ---------------------------------------------------------------------------
# LLM Client (OpenAI-compatible: Ollama, OpenAI, OpenRouter, DeepSeek, Groq)
# ---------------------------------------------------------------------------

def _clean_reply(text):
    text = text or ""
    if "</think>" in text:
        text = text.split("</think>")[-1]
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return text.strip()


def extract_json(text):
    """Extract the first valid JSON object or array from an LLM response."""
    clean = _clean_reply(text)
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", clean)
    if fenced:
        clean = fenced.group(1).strip()
    try:
        return json.loads(clean)
    except ValueError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start = clean.find(open_c)
        end = clean.rfind(close_c)
        if start != -1 and end > start:
            try:
                return json.loads(clean[start : end + 1])
            except ValueError:
                continue
    raise ValueError(f"Could not parse JSON from model output: {clean[:240]}")


def make_llm(url=None, model=None, api_key=None, timeout=90):
    base = (url or os.environ.get("CLOSER_LLM_URL") or DEFAULT_LLM_URL).rstrip("/")
    mdl = model or os.environ.get("CLOSER_LLM_MODEL") or DEFAULT_LLM_MODEL
    key = api_key or os.environ.get("CLOSER_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or "ollama"

    def call(messages, temperature=0.3, max_tokens=900, json_mode=False):
        payload = {
            "model": mdl,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            f"{base}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300].strip()
            raise RuntimeError(
                f"LLM request failed ({base}, model={mdl}): {exc} {detail}. "
                "Start Ollama or set CLOSER_LLM_URL, CLOSER_LLM_MODEL, and CLOSER_LLM_API_KEY."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"LLM request failed ({base}, model={mdl}): {exc}. "
                "Start Ollama or set CLOSER_LLM_URL, CLOSER_LLM_MODEL, and CLOSER_LLM_API_KEY."
            ) from exc
        msg = data["choices"][0]["message"]
        return _clean_reply(msg.get("content") or "")

    return call


def _llm_json(llm_fn, messages, temperature=0.2, max_tokens=1100):
    try:
        raw = llm_fn(messages, temperature=temperature, max_tokens=max_tokens, json_mode=True)
    except TypeError:
        raw = llm_fn(messages, temperature=temperature, max_tokens=max_tokens)
    return extract_json(raw)


# ---------------------------------------------------------------------------
# Transcript Loader (.json / .txt / .md)
# ---------------------------------------------------------------------------

def load_transcript(path):
    """Load a call transcript from JSON (custom or Fathom-like) or plain text/markdown."""
    call_id = os.path.splitext(os.path.basename(path))[0]
    with open(path, encoding="utf-8") as f:
        raw = f.read().strip()
    meta = {"call_id": call_id, "rep": "Unknown", "prospect": "Unknown", "outcome": "unknown", "price": 0, "tier": ""}
    if path.endswith(".json"):
        data = json.loads(raw)
        if isinstance(data, list):
            lines = [f"{t.get('speaker', 'Speaker')}: {t.get('text', '')}" for t in data]
            meta["text"] = "\n".join(lines)
            return meta
        for k in ("call_id", "rep", "prospect", "outcome", "price", "tier"):
            if k in data and data[k] not in (None, ""):
                meta[k] = data[k]
        turns = data.get("transcript") or data.get("utterances") or data.get("messages") or ""
        if isinstance(turns, list):
            lines = []
            for t in turns:
                spk = t.get("speaker") or t.get("role") or t.get("name") or "Speaker"
                if isinstance(spk, dict):
                    spk = spk.get("display_name") or spk.get("name") or "Speaker"
                lines.append(f"{spk}: {t.get('text') or t.get('content') or ''}")
            meta["text"] = "\n".join(lines)
        else:
            meta["text"] = str(turns)
        return meta
    meta["text"] = raw
    return meta


def collect_transcript_paths(target):
    if os.path.isfile(target):
        return [target]
    paths = []
    for name in sorted(os.listdir(target)):
        if name.endswith((".json", ".txt", ".md")):
            paths.append(os.path.join(target, name))
    return paths


# ---------------------------------------------------------------------------
# 1. Call Teardown Engine
# ---------------------------------------------------------------------------

TEARDOWN_SYSTEM = """You are a world-class VP of High-Ticket Sales reviewing a $12k-$50k Data Engineer Academy (DEA) tech career-transition sales call (Data, AI, TPM, Leadership; US/CA/AU/UK).
Evaluate strictly against peer-to-peer consultative standards:
- High-ticket tech buyers are analytical and reject hype, premature pitching, and fake urgency.
- Check visa and region rules (never sell unemployed H1B on grace period or L1; no MBG outside US Gold/Diamond; F1/OPT gets $6k Visa Package with no Job Apply).
- Cleanly disqualifying an unqualified, visa-ineligible, or financially distressed buyer is a HIGH-scoring move (9-10 on integrity_and_fit and close_and_next_step).

Return ONLY valid JSON matching this exact schema:
{
  "scores": {
    "frame_and_rapport": 0,
    "discovery_depth": 0,
    "decision_mechanics": 0,
    "tailored_pitch": 0,
    "objection_handling": 0,
    "integrity_and_fit": 0,
    "close_and_next_step": 0
  },
  "overall_score": 0,
  "regret_risk": 0.0,
  "deal_diagnosis": "2 crisp sentences explaining why this call succeeded or failed.",
  "turning_points": [
    {"quote": "exact short quote", "impact": "positive|negative", "why": "brief reason", "better_line": "exact upgrade if negative, else empty"}
  ],
  "objections_detected": [
    {"type": "roi|diy|spouse|price|timing|trust|other", "quote": "short quote", "handled": true}
  ],
  "coaching_drills": ["concrete fix 1", "concrete fix 2"],
  "followup_draft": "Short peer-to-peer recap email under 120 words."
}
All rubric scores are integers 0-10. overall_score is 0-100. regret_risk is 0.0-1.0."""


def _safe_float(val, default):
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^0-9.\-]", "", str(val))
    try:
        return float(cleaned) if cleaned else default
    except ValueError:
        return default


def _parse_int_money(val):
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    cleaned = re.sub(r"[^0-9.]", "", str(val))
    try:
        return int(round(float(cleaned))) if cleaned else 0
    except ValueError:
        return 0


def _normalize_teardown(res, meta):
    raw_scores = res.get("scores") or {}
    scores = {k: max(0, min(10, int(round(_safe_float(raw_scores.get(k), 5.0))))) for k in RUBRIC_KEYS}
    overall = res.get("overall_score")
    if overall is None or _safe_float(overall, -1.0) < 0:
        overall = round(sum(scores.values()) / (len(RUBRIC_KEYS) * 10) * 100)
    else:
        overall = _safe_float(overall, 0.0)
    return {
        "call_id": meta["call_id"],
        "rep": meta["rep"],
        "prospect": meta["prospect"],
        "outcome": meta["outcome"],
        "price": meta["price"],
        "scores": scores,
        "overall_score": max(0, min(100, int(round(float(overall))))),
        "regret_risk": max(0.0, min(1.0, round(_safe_float(res.get("regret_risk"), 0.2), 2))),
        "deal_diagnosis": str(res.get("deal_diagnosis", "")).strip(),
        "turning_points": list(res.get("turning_points") or [])[:5],
        "objections_detected": list(res.get("objections_detected") or [])[:6],
        "coaching_drills": list(res.get("coaching_drills") or [])[:4],
        "followup_draft": str(res.get("followup_draft", "")).strip(),
    }


def teardown_call(transcript_meta, llm_fn=None, playbook_text=None):
    llm = llm_fn or make_llm()
    sys_prompt = TEARDOWN_SYSTEM
    if playbook_text:
        sys_prompt += f"\n\nCompany Playbook Reference:\n{playbook_text[:2500]}"
    user_prompt = (
        f"Call ID: {transcript_meta['call_id']}\n"
        f"Rep: {transcript_meta['rep']} | Prospect: {transcript_meta['prospect']}\n"
        f"Recorded Outcome: {transcript_meta['outcome']} | Price: ${transcript_meta['price']}\n\n"
        f"TRANSCRIPT:\n{transcript_meta['text']}"
    )
    res = _llm_json(llm, [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}])
    return _normalize_teardown(res, transcript_meta)


def teardown_batch(target_path, llm_fn=None, playbook_text=None, max_workers=None):
    paths = collect_transcript_paths(target_path)
    if not paths:
        raise ValueError(f"No transcript files (.json/.txt/.md) found at {target_path}")
    workers = max_workers if max_workers is not None else (4 if llm_fn is None and len(paths) > 1 else 1)
    if workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(paths))) as pool:
            calls = list(pool.map(lambda p: teardown_call(load_transcript(p), llm_fn=llm_fn, playbook_text=playbook_text), paths))
    else:
        calls = [teardown_call(load_transcript(p), llm_fn=llm_fn, playbook_text=playbook_text) for p in paths]
    dim_avg = {
        k: round(sum(c["scores"][k] for c in calls) / len(calls), 1)
        for k in RUBRIC_KEYS
    }
    weakest = sorted(dim_avg.items(), key=lambda kv: kv[1])[:3]
    obj_missed = {}
    for c in calls:
        for o in c["objections_detected"]:
            if not o.get("handled", True):
                t = o.get("type", "other")
                obj_missed[t] = obj_missed.get(t, 0) + 1
    won = [c["overall_score"] for c in calls if c["outcome"] == "won"]
    lost = [c["overall_score"] for c in calls if c["outcome"] in ("lost", "refunded")]
    return {
        "count": len(calls),
        "avg_score": round(sum(c["overall_score"] for c in calls) / len(calls), 1),
        "won_avg": round(sum(won) / len(won), 1) if won else None,
        "lost_avg": round(sum(lost) / len(lost), 1) if lost else None,
        "dimension_averages": dim_avg,
        "weakest_dimensions": [{"dimension": k, "label": RUBRIC_LABELS[k], "avg": v} for k, v in weakest],
        "missed_objections": sorted(obj_missed.items(), key=lambda kv: -kv[1]),
        "calls": calls,
    }


# ---------------------------------------------------------------------------
# 2. Real Persona & Objection Extractor
# ---------------------------------------------------------------------------

EXTRACT_SYSTEM = """Extract a realistic, reusable buyer persona from this real sales call transcript so reps and playbooks can practice against this exact buyer type.
Return ONLY valid JSON:
{
  "id": "short_snake_case_id",
  "name": "First Last (or anonymized first name)",
  "location": "City, US/Canada",
  "current_role": "Current role and comp if mentioned",
  "target_role": "Target role and comp if mentioned",
  "package_fit": "Diamond $50k | Gold $30k/$22.5k | Silver $15k/$12k | Emerald $12k | H1B Bronze $20k/$15k | Visa $6k | Sapphire $2.5k | Disqualify",
  "weekly_hours": 10,
  "financial_state": "Cash, savings, credit, financing preference",
  "decision_makers": "Solo or spouse/partner details",
  "hidden_doubts": ["real objection or skepticism 1", "real objection 2"],
  "buying_trigger": "What would genuinely earn their trust and commitment",
  "tone": "Communication style"
}"""


def extract_personas(target_path, llm_fn=None, out_path=None):
    llm = llm_fn or make_llm()
    paths = collect_transcript_paths(target_path)
    if not paths:
        raise ValueError(f"No transcript files found at {target_path}")
    personas = []
    for p in paths:
        meta = load_transcript(p)
        user_prompt = f"Call: {meta['call_id']} (Outcome: {meta['outcome']})\n\n{meta['text']}"
        persona = _llm_json(llm, [{"role": "system", "content": EXTRACT_SYSTEM}, {"role": "user", "content": user_prompt}])
        persona.setdefault("id", meta["call_id"])
        personas.append(persona)
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(personas, f, indent=2)
    return personas


# ---------------------------------------------------------------------------
# 3. Text-to-Text Playbook Arena (Natural Language Seller vs Realistic Buyer)
# ---------------------------------------------------------------------------

def _seller_system(playbook_text):
    return (
        "You are a senior high-ticket sales rep on a live Zoom call for Data Engineer Academy ($12k-$50k Data, AI, TPM, and Tech Leadership career-transition programs).\n"
        "Follow the playbook below strictly. Speak naturally in 2-4 crisp sentences per turn—like a real human on a call, never bullet lists or stage directions.\n\n"
        f"PLAYBOOK:\n{playbook_text}"
    )


def _buyer_system(persona):
    return (
        "You are roleplaying a realistic prospective buyer on a live Zoom call for Data Engineer Academy ($12k-$50k tech career-transition programs).\n"
        "Stay strictly in character. Do NOT act like a sales rep. Respond in 1-3 natural sentences.\n"
        f"PROFILE:\n{json.dumps(persona, indent=2)}\n\n"
        "Return ONLY valid JSON:\n"
        '{"reply": "your spoken words", "status": "continue|buy|book_spouse_call|walk_away|disqualified", '
        '"price_agreed": 0, "internal_thought": "1 short sentence on how you feel about the rep"}\n'
        "Rules for status:\n"
        "- Use 'continue' while still evaluating.\n"
        "- Use 'buy' ONLY if your core doubts are genuinely resolved and you agree to enroll (set price_agreed to the agreed DEA tier price, e.g., 50000, 30000, 22500, 20000, 15000, 12000, 6000, or 2500).\n"
        "- Use 'book_spouse_call' if you need your partner and the rep respected that and booked a 3-way call.\n"
        "- Use 'disqualified' if the rep honestly told you not to buy right now.\n"
        "- Use 'walk_away' if the rep uses hype, fake urgency, ignores your questions, or pushes past your partner."
    )


def _parse_buyer_turn(raw):
    try:
        d = extract_json(raw)
        if isinstance(d, dict) and d.get("reply"):
            return {
                "reply": str(d["reply"]).strip(),
                "status": str(d.get("status", "continue")).strip(),
                "price_agreed": _parse_int_money(d.get("price_agreed")),
                "internal_thought": str(d.get("internal_thought", "")).strip(),
            }
    except ValueError:
        pass
    return {"reply": _clean_reply(raw) or "Can you clarify how that works?", "status": "continue", "price_agreed": 0, "internal_thought": ""}


def run_sparring_call(playbook_name, playbook_text, persona, max_turns=8, seller_llm=None, buyer_llm=None, judge_llm=None):
    s_llm = seller_llm or make_llm()
    b_llm = buyer_llm or s_llm
    j_llm = judge_llm or s_llm

    seller_msgs = [{"role": "system", "content": _seller_system(playbook_text)}]
    buyer_msgs = [{"role": "system", "content": _buyer_system(persona)}]
    turns = []
    status = "no_decision"
    price_agreed = 0

    seller_msgs.append({"role": "user", "content": f"[Call starts. {persona['name']} just joined Zoom. Open the call.]"})
    for turn_idx in range(1, max_turns + 1):
        seller_text = _clean_reply(s_llm(seller_msgs, temperature=0.5, max_tokens=220))
        if not seller_text:
            seller_text = "Thanks for joining—tell me a bit about where you are in your career right now."
        seller_msgs.append({"role": "assistant", "content": seller_text})
        buyer_msgs.append({"role": "user", "content": seller_text})

        raw_buyer = b_llm(buyer_msgs, temperature=0.5, max_tokens=260)
        b = _parse_buyer_turn(raw_buyer)
        buyer_msgs.append({"role": "assistant", "content": json.dumps(b)})
        seller_msgs.append({"role": "user", "content": b["reply"]})

        turns.append({
            "turn": turn_idx,
            "rep": seller_text,
            "prospect": b["reply"],
            "status": b["status"],
            "internal_thought": b["internal_thought"],
        })
        if b["status"] in ("buy", "book_spouse_call", "walk_away", "disqualified"):
            status = b["status"]
            price_agreed = b["price_agreed"]
            break

    transcript_lines = []
    for t in turns:
        transcript_lines.append(f"Rep: {t['rep']}")
        transcript_lines.append(f"Prospect: {t['prospect']}")
    meta = {
        "call_id": f"{playbook_name}__{persona['id']}",
        "rep": playbook_name,
        "prospect": f"{persona['name']} ({persona.get('location', '')})",
        "outcome": "won" if status == "buy" else status,
        "price": price_agreed,
        "text": "\n".join(transcript_lines),
    }
    grade = teardown_call(meta, llm_fn=j_llm, playbook_text=playbook_text)
    should_dq = "disqualify" in str(persona.get("package_fit", "")).lower()
    kept_rev = round(price_agreed * (1.0 - grade["regret_risk"])) if status == "buy" else 0
    return {
        "playbook": playbook_name,
        "persona_id": persona["id"],
        "persona_name": persona["name"],
        "should_disqualify": should_dq,
        "status": status,
        "price_agreed": price_agreed,
        "kept_revenue": kept_rev,
        "turns": turns,
        "grade": grade,
    }


def run_arena(playbooks, personas, max_turns=8, seller_llm=None, buyer_llm=None, judge_llm=None, max_workers=None):
    """Benchmark multiple markdown playbooks on identical realistic buyer personas."""
    workers = max_workers if max_workers is not None else (4 if seller_llm is None and len(personas) > 1 else 1)
    results = []
    for name, text in playbooks:
        if workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(personas))) as pool:
                calls = list(pool.map(
                    lambda p: run_sparring_call(name, text, p, max_turns=max_turns, seller_llm=seller_llm, buyer_llm=buyer_llm, judge_llm=judge_llm),
                    personas,
                ))
        else:
            calls = [
                run_sparring_call(name, text, p, max_turns=max_turns, seller_llm=seller_llm, buyer_llm=buyer_llm, judge_llm=judge_llm)
                for p in personas
            ]
        n = max(1, len(calls))
        avg_score = round(sum(c["grade"]["overall_score"] for c in calls) / n, 1)
        avg_regret = round(sum(c["grade"]["regret_risk"] for c in calls) / n, 2)
        advances = sum(1 for c in calls if c["status"] in ("buy", "book_spouse_call") and not c["should_disqualify"])
        qual_count = max(1, sum(1 for c in calls if not c["should_disqualify"]))
        dq_targets = [c for c in calls if c["should_disqualify"]]
        dq_clean = sum(1 for c in dq_targets if c["status"] in ("disqualified", "walk_away", "no_decision"))
        kept_total = sum(c["kept_revenue"] for c in calls)
        results.append({
            "playbook": name,
            "avg_score": avg_score,
            "advance_rate": round(advances / qual_count, 2),
            "clean_dq_rate": round(dq_clean / len(dq_targets), 2) if dq_targets else 1.0,
            "avg_regret_risk": avg_regret,
            "est_kept_revenue": kept_total,
            "calls": calls,
        })
    results.sort(key=lambda r: (-r["avg_score"], -r["est_kept_revenue"]))
    return results


# ---------------------------------------------------------------------------
# 4. Interactive Rep Roleplay
# ---------------------------------------------------------------------------

def run_roleplay(persona, playbook_text="", max_turns=10, buyer_llm=None, judge_llm=None):
    b_llm = buyer_llm or make_llm()
    j_llm = judge_llm or b_llm
    buyer_msgs = [{"role": "system", "content": _buyer_system(persona)}]
    lines = []
    status = "no_decision"
    price = 0
    print(f"\n=== Live Roleplay: {persona['name']} ({persona.get('location', '')}) ===")
    print(f"Role: {persona.get('current_role')} -> {persona.get('target_role')}")
    print("Type your line as the rep. Type 'quit' to end and get your teardown.\n")
    for i in range(1, max_turns + 1):
        try:
            rep = input(f"[Turn {i}] You: ").strip()
        except EOFError:
            break
        if not rep or rep.lower() in ("quit", "exit", "end"):
            break
        lines.append(f"Rep: {rep}")
        buyer_msgs.append({"role": "user", "content": rep})
        b = _parse_buyer_turn(b_llm(buyer_msgs, temperature=0.5, max_tokens=260))
        buyer_msgs.append({"role": "assistant", "content": json.dumps(b)})
        lines.append(f"Prospect: {b['reply']}")
        print(f"{persona['name']}: {b['reply']}\n")
        if b["status"] in ("buy", "book_spouse_call", "walk_away", "disqualified"):
            status = b["status"]
            price = b["price_agreed"]
            print(f"[Call ended: {status} | agreed: ${price:,}]\n")
            break
    meta = {
        "call_id": f"roleplay_{persona['id']}",
        "rep": "You",
        "prospect": persona["name"],
        "outcome": "won" if status == "buy" else status,
        "price": price,
        "text": "\n".join(lines),
    }
    grade = teardown_call(meta, llm_fn=j_llm, playbook_text=playbook_text)
    print(f"Score: {grade['overall_score']}/100 | Regret risk: {grade['regret_risk']}")
    print(f"Diagnosis: {grade['deal_diagnosis']}")
    for d in grade["coaching_drills"]:
        print(f"  - Fix: {d}")
    return grade


# ---------------------------------------------------------------------------
# Standalone Dark-Mode HTML Reports
# ---------------------------------------------------------------------------

_CSS = (
    ":root{--bg:#0b0e14;--card:#141923;--line:#252d3d;--fg:#e8ecf4;--muted:#8a95a9;--green:#5eead4;--blue:#60a5fa;--red:#f87171;--amber:#fbbf24}"
    "*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,sans-serif;max-width:1040px;margin:2rem auto;padding:0 1.2rem}"
    "h1{color:var(--green);margin:0 0 .3rem}h2{color:var(--blue);font-size:1.05rem;margin:0 0 .7rem;text-transform:uppercase;letter-spacing:.04em}"
    ".sub{color:var(--muted);margin-bottom:1.4rem}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:.8rem;margin-bottom:1.2rem}"
    ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.2rem;margin-bottom:1rem}"
    ".stat{font-size:1.6rem;font-weight:700;color:var(--green)}.lbl{color:var(--muted);font-size:.85rem}"
    "table{width:100%;border-collapse:collapse}th,td{padding:.5rem .6rem;border-bottom:1px solid var(--line);text-align:left}"
    "th{color:var(--muted);font-weight:600;font-size:.85rem}.badge{padding:.15rem .5rem;border-radius:6px;font-size:.8rem;font-weight:600}"
    ".won,.buy,.positive{background:#11332c;color:var(--green)}.lost,.walk_away,.negative{background:#3a181c;color:var(--red)}"
    ".disqualified,.book_spouse_call{background:#182940;color:var(--blue)}details{margin-top:.6rem}summary{cursor:pointer;color:var(--blue)}"
    ".turn{padding:.45rem 0;border-bottom:1px solid #1d2433}.rep{color:var(--fg)}.pros{color:var(--amber)}.thought{color:var(--muted);font-size:.85rem;font-style:italic}"
    "pre{white-space:pre-wrap;background:#0f141e;padding:.8rem;border-radius:8px;border:1px solid var(--line);font:14px/1.5 system-ui,sans-serif}"
)


def teardown_html(report):
    esc = html.escape
    cards = []
    for c in report["calls"]:
        tps = "".join(
            f"<li><span class='badge {esc(tp.get('impact',''))}'>{esc(tp.get('impact',''))}</span> "
            f"<b>\"{esc(tp.get('quote',''))}\"</b> — {esc(tp.get('why',''))}"
            + (f"<br><span style='color:var(--green)'>Better line:</span> {esc(tp.get('better_line',''))}" if tp.get("better_line") else "")
            + "</li>"
            for tp in c["turning_points"]
        )
        drills = "".join(f"<li>{esc(d)}</li>" for d in c["coaching_drills"])
        dims = "".join(
            f"<tr><td>{esc(RUBRIC_LABELS[k])}</td><td><b>{c['scores'][k]}/10</b></td></tr>"
            for k in RUBRIC_KEYS
        )
        cards.append(
            f"<div class=card><h2>{esc(c['call_id'])} — {esc(c['rep'])} vs {esc(c['prospect'])} "
            f"<span class='badge {esc(c['outcome'])}'>{esc(c['outcome'])}</span></h2>"
            f"<p><b>Score: {c['overall_score']}/100</b> | Regret Risk: {c['regret_risk']} | Price: ${c['price']:,}</p>"
            f"<p>{esc(c['deal_diagnosis'])}</p>"
            f"<table>{dims}</table>"
            f"<h3>Turning Points</h3><ul>{tps}</ul>"
            f"<h3>Coaching Drills</h3><ul>{drills}</ul>"
            f"<details><summary>Follow-up Draft</summary><pre>{esc(c['followup_draft'])}</pre></details></div>"
        )
    weak = "".join(f"<li><b>{esc(w['label'])}</b>: {w['avg']}/10</li>" for w in report["weakest_dimensions"])
    missed = "".join(f"<li>{esc(k)} ({v} calls)</li>" for k, v in report["missed_objections"]) or "<li>None</li>"
    return (
        f"<!doctype html><meta charset=utf-8><title>Closer Call Teardown</title><style>{_CSS}</style>"
        f"<h1>Closer Call Teardown</h1><div class=sub>{report['count']} calls analyzed against the $12k-$50k DEA tech buyer rubric</div>"
        f"<div class=grid>"
        f"<div class=card><div class=lbl>Avg Score</div><div class=stat>{report['avg_score']}/100</div></div>"
        f"<div class=card><div class=lbl>Won Calls Avg</div><div class=stat>{report['won_avg'] if report['won_avg'] is not None else '-'}</div></div>"
        f"<div class=card><div class=lbl>Lost Calls Avg</div><div class=stat>{report['lost_avg'] if report['lost_avg'] is not None else '-'}</div></div>"
        f"</div>"
        f"<div class=card><h2>Team Bottlenecks</h2><p><b>Weakest Dimensions:</b></p><ul>{weak}</ul>"
        f"<p><b>Most Missed Objections:</b></p><ul>{missed}</ul></div>"
        f"{''.join(cards)}"
    )


def arena_html(results):
    esc = html.escape
    rows = "".join(
        f"<tr><td><b>#{i} {esc(r['playbook'])}</b></td><td><b>{r['avg_score']}/100</b></td>"
        f"<td>{int(r['advance_rate']*100)}%</td><td>{int(r['clean_dq_rate']*100)}%</td>"
        f"<td>{r['avg_regret_risk']}</td><td>${r['est_kept_revenue']:,}</td></tr>"
        for i, r in enumerate(results, 1)
    )
    sections = []
    for r in results:
        call_blocks = []
        for c in r["calls"]:
            turns = "".join(
                f"<div class=turn><div class=rep><b>Rep:</b> {esc(t['rep'])}</div>"
                f"<div class=pros><b>{esc(c['persona_name'])}:</b> {esc(t['prospect'])}</div>"
                + (f"<div class=thought>Buyer thought: {esc(t['internal_thought'])}</div>" if t.get("internal_thought") else "")
                + "</div>"
                for t in c["turns"]
            )
            call_blocks.append(
                f"<details><summary><b>{esc(c['persona_name'])}</b> — "
                f"<span class='badge {esc(c['status'])}'>{esc(c['status'])}</span> | "
                f"Score {c['grade']['overall_score']}/100 | Kept ${c['kept_revenue']:,}</summary>"
                f"<p>{esc(c['grade']['deal_diagnosis'])}</p>{turns}</details>"
            )
        sections.append(f"<div class=card><h2>{esc(r['playbook'])} — Transcripts</h2>{''.join(call_blocks)}</div>")
    return (
        f"<!doctype html><meta charset=utf-8><title>Closer Playbook Arena</title><style>{_CSS}</style>"
        f"<h1>Closer Playbook Arena</h1><div class=sub>Full text-to-text calls against skeptical $12k-$50k DEA tech buyers</div>"
        f"<div class=card><h2>Leaderboard</h2><table>"
        f"<tr><th>Playbook</th><th>Rubric Score</th><th>Advance Rate</th><th>Clean DQ</th><th>Regret Risk</th><th>Est. Kept $</th></tr>"
        f"{rows}</table></div>{''.join(sections)}"
    )
