#!/usr/bin/env python3
"""Local CLI for the closer skill. Standard library only.

    closer.py install [--target all|claude|codex|antigravity] [--bin] [--uninstall]
    closer.py remind 25m "Check Fathom recap for Marcus" [--open page.html]
    closer.py list | check | cancel <id>
    closer.py brief brief.json > brief.html
    closer.py view page.html
    closer.py teardown <transcript_or_dir> [--html out.html] [--json out.json] [--open]
    closer.py extract-personas <transcript_dir> --out personas.json
    closer.py arena <playbook1.md> [playbook2.md ...] [--personas p.json] [--turns 8] [--html out.html] [--open]
    closer.py roleplay [persona_id] [--personas p.json] [--turns 10]
"""
import argparse
import html
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import webbrowser

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)
DEFAULT_PLAYBOOK = os.path.join(SKILL_DIR, "playbook.md")
DEFAULT_PERSONAS = os.path.join(SKILL_DIR, "samples", "personas.json")
sys.path.insert(0, SCRIPT_DIR)

STORE = os.path.expanduser("~/.closer/reminders.json")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
HARNESS_TARGETS = {
    "claude": "~/.claude/skills/closer",
    "codex": "~/.codex/skills/closer",
    "antigravity": "~/.gemini/skills/closer",
}


def seconds(text):
    return int(text[:-1]) * UNITS[text[-1]]


def load():
    try:
        with open(STORE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save(items):
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    with open(STORE, "w") as f:
        json.dump(items, f, indent=1)


def notify(msg):
    system = platform.system()
    if system == "Darwin":
        cmd = ["osascript", "-e", f'display notification {json.dumps(msg)} with title "Closer"']
    elif system == "Linux":
        cmd = ["notify-send", "-u", "critical", "Closer", msg]
    else:
        cmd = None
    try:
        if cmd:
            subprocess.run(cmd, check=True, timeout=10)
            return
    except (OSError, subprocess.SubprocessError):
        pass
    print("\a" + msg, file=sys.stderr)


def fire(item):
    notify(item["msg"])
    if item.get("open"):
        webbrowser.open("file://" + os.path.abspath(item["open"]))
    save([i for i in load() if i["id"] != item["id"]])


def fire_by_id(item_id):
    for i in load():
        if i["id"] == item_id:
            fire(i)
            return True
    return False


def _schedule_native(item, delay_sec):
    system = platform.system()
    script_path = os.path.abspath(__file__)
    if system == "Linux" and shutil.which("systemd-run"):
        try:
            subprocess.run(
                [
                    "systemd-run",
                    "--user",
                    f"--unit=closer-{item['id']}",
                    f"--on-active={max(1, int(delay_sec))}s",
                    sys.executable,
                    script_path,
                    "fire",
                    item["id"],
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return "systemd"
        except (OSError, subprocess.SubprocessError):
            return None
    if system == "Darwin" and shutil.which("launchctl"):
        try:
            due_lt = time.localtime(item["due"])
            label = f"com.closer.timer.{item['id']}"
            plist_dir = os.path.expanduser("~/Library/LaunchAgents")
            os.makedirs(plist_dir, exist_ok=True)
            plist_path = os.path.join(plist_dir, f"{label}.plist")
            plist = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                "<plist version=\"1.0\"><dict>"
                f"<key>Label</key><string>{label}</string>"
                "<key>ProgramArguments</key><array>"
                f"<string>{sys.executable}</string><string>{script_path}</string>"
                f"<string>fire</string><string>{item['id']}</string></array>"
                "<key>StartCalendarInterval</key><dict>"
                f"<key>Month</key><integer>{due_lt.tm_mon}</integer>"
                f"<key>Day</key><integer>{due_lt.tm_mday}</integer>"
                f"<key>Hour</key><integer>{due_lt.tm_hour}</integer>"
                f"<key>Minute</key><integer>{due_lt.tm_min}</integer></dict>"
                "</dict></plist>"
            )
            with open(plist_path, "w") as f:
                f.write(plist)
            subprocess.run(["launchctl", "load", plist_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return "launchd"
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def remind(delay, msg, open_path=None):
    delay_sec = seconds(delay)
    due = time.time() + delay_sec
    item = {"id": f"{int(due)}-{os.getpid()}", "due": due, "msg": msg, "open": open_path}
    save(load() + [item])
    backend = _schedule_native(item, delay_sec)
    if not backend:
        backend = "detached"
        code = (
            "import time,sys,json;sys.path.insert(0,%r);import closer;i=json.loads(sys.argv[1]);"
            "time.sleep(max(0,i['due']-time.time()));"
            "closer.fire(i) if any(x['id']==i['id'] for x in closer.load()) else None"
            % SCRIPT_DIR
        )
        subprocess.Popen(
            [sys.executable, "-c", code, json.dumps(item)],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    print(f"reminder [{item['id']}] set via {backend} for {time.strftime('%a %H:%M', time.localtime(due))}: {msg}")
    return item


def install_skill(targets=None, install_bin=False, uninstall=False, home_override=None):
    selected = targets or list(HARNESS_TARGETS.keys())
    if "all" in selected:
        selected = list(HARNESS_TARGETS.keys())
    results = []
    for name in selected:
        if name not in HARNESS_TARGETS:
            raise ValueError(f"Unknown target: {name}")
        raw = HARNESS_TARGETS[name]
        dst = os.path.join(home_override, raw[2:]) if home_override else os.path.expanduser(raw)
        if uninstall:
            if os.path.islink(dst) or os.path.isfile(dst):
                os.unlink(dst)
                results.append(f"removed {dst}")
            elif os.path.isdir(dst):
                shutil.rmtree(dst)
                results.append(f"removed {dst}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.islink(dst):
            os.unlink(dst)
        elif os.path.isdir(dst):
            shutil.rmtree(dst)
        os.symlink(SKILL_DIR, dst)
        results.append(f"linked {name}: {dst} -> {SKILL_DIR}")

    if install_bin:
        bin_dir = os.path.join(home_override, ".local/bin") if home_override else os.path.expanduser("~/.local/bin")
        bin_dst = os.path.join(bin_dir, "closer")
        if uninstall:
            if os.path.islink(bin_dst) or os.path.exists(bin_dst):
                os.unlink(bin_dst)
                results.append(f"removed {bin_dst}")
        else:
            os.makedirs(bin_dir, exist_ok=True)
            if os.path.islink(bin_dst) or os.path.exists(bin_dst):
                os.unlink(bin_dst)
            os.chmod(os.path.abspath(__file__), 0o755)
            os.symlink(os.path.abspath(__file__), bin_dst)
            results.append(f"linked cli: {bin_dst}")
    return results


def brief_html(b):
    sections = []
    for k, v in b.items():
        if k == "title":
            continue
        items = v if isinstance(v, list) else [v]
        body = "".join(
            f"<label class=item><input type=checkbox><span>{html.escape(str(x))}</span></label>"
            for x in items
        )
        sections.append(f"<section class=card><h2>{html.escape(str(k))}</h2>{body}</section>")
    title = html.escape(str(b.get("title", "Call brief")))
    return (
        "<!doctype html><meta charset=utf-8><title>" + title + "</title>"
        "<style>:root{--bg:#0b0e14;--card:#141923;--line:#252d3d;--fg:#e8ecf4;--accent:#5eead4;--blue:#60a5fa}"
        "body{font:16px/1.55 system-ui,-apple-system,sans-serif;max-width:780px;margin:2.5rem auto;padding:0 1.2rem;background:var(--bg);color:var(--fg)}"
        "h1{color:var(--accent);margin:0 0 1.2rem;font-size:1.85rem}h2{color:var(--blue);margin:0 0 .7rem;font-size:1.05rem;text-transform:uppercase;letter-spacing:.05em}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.2rem;margin-bottom:1rem}"
        ".item{display:flex;gap:.65rem;align-items:flex-start;margin:.45rem 0;cursor:pointer}"
        ".item input:checked+span{text-decoration:line-through;opacity:.55}</style>"
        f"<h1>{title}</h1>{''.join(sections)}"
    )


def _add_llm_flags(p):
    p.add_argument("--url", help="OpenAI-compatible API base URL (default: CLOSER_LLM_URL or Ollama)")
    p.add_argument("--model", help="Model name (default: CLOSER_LLM_MODEL)")
    p.add_argument("--api-key", help="API key (default: CLOSER_LLM_API_KEY or OPENAI_API_KEY)")


def _write_text(path, content):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def main(argv):
    parser = argparse.ArgumentParser(prog="closer", add_help=True)
    sub = parser.add_subparsers(dest="cmd")

    p_inst = sub.add_parser("install")
    p_inst.add_argument("--target", default="all")
    p_inst.add_argument("--bin", action="store_true")
    p_inst.add_argument("--uninstall", action="store_true")

    p_rem = sub.add_parser("remind")
    p_rem.add_argument("delay")
    p_rem.add_argument("msg")
    p_rem.add_argument("--open", dest="open_path")

    sub.add_parser("list")
    sub.add_parser("check")
    p_can = sub.add_parser("cancel")
    p_can.add_argument("id")
    p_fire = sub.add_parser("fire")
    p_fire.add_argument("id")

    p_view = sub.add_parser("view")
    p_view.add_argument("path")
    p_brief = sub.add_parser("brief")
    p_brief.add_argument("path")

    p_td = sub.add_parser("teardown")
    p_td.add_argument("target", help="Transcript file (.json/.txt/.md) or directory")
    p_td.add_argument("--playbook", default=DEFAULT_PLAYBOOK)
    p_td.add_argument("--html", dest="html_out")
    p_td.add_argument("--json", dest="json_out")
    p_td.add_argument("--open", action="store_true")
    _add_llm_flags(p_td)

    p_ex = sub.add_parser("extract-personas")
    p_ex.add_argument("target", help="Transcript file or directory")
    p_ex.add_argument("--out", required=True)
    _add_llm_flags(p_ex)

    p_ar = sub.add_parser("arena")
    p_ar.add_argument("playbooks", nargs="+", help="One or more markdown playbook files")
    p_ar.add_argument("--personas", default=DEFAULT_PERSONAS)
    p_ar.add_argument("--turns", type=int, default=8)
    p_ar.add_argument("--html", dest="html_out")
    p_ar.add_argument("--json", dest="json_out")
    p_ar.add_argument("--open", action="store_true")
    _add_llm_flags(p_ar)

    p_rp = sub.add_parser("roleplay")
    p_rp.add_argument("persona_id", nargs="?")
    p_rp.add_argument("--personas", default=DEFAULT_PERSONAS)
    p_rp.add_argument("--playbook", default=DEFAULT_PLAYBOOK)
    p_rp.add_argument("--turns", type=int, default=10)
    _add_llm_flags(p_rp)

    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        sys.exit(1)

    if args.cmd == "remind":
        remind(args.delay, args.msg, args.open_path)
    elif args.cmd == "list":
        for i in load():
            late = " (OVERDUE)" if i["due"] < time.time() else ""
            print(i["id"], time.strftime("%a %d %b %H:%M", time.localtime(i["due"])), i["msg"], late)
    elif args.cmd == "cancel":
        items = load()
        kept = [i for i in items if i["id"] != args.id]
        save(kept)
        print("cancelled" if len(kept) < len(items) else "not found")
    elif args.cmd == "fire":
        fire_by_id(args.id)
    elif args.cmd == "check":
        for i in load():
            if i["due"] < time.time():
                fire(i)
    elif args.cmd == "view":
        webbrowser.open("file://" + os.path.abspath(args.path))
    elif args.cmd == "brief":
        print(brief_html(json.load(open(args.path, encoding="utf-8"))))
    elif args.cmd == "install":
        for line in install_skill([args.target], install_bin=args.bin, uninstall=args.uninstall):
            print(line)
    elif args.cmd == "teardown":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        pb = open(args.playbook, encoding="utf-8").read() if args.playbook and os.path.exists(args.playbook) else None
        report = engine.teardown_batch(args.target, llm_fn=llm, playbook_text=pb)
        if args.json_out:
            _write_text(args.json_out, json.dumps(report, indent=2))
        if args.html_out:
            _write_text(args.html_out, engine.teardown_html(report))
            if args.open:
                webbrowser.open("file://" + os.path.abspath(args.html_out))
        print(json.dumps({k: v for k, v in report.items() if k != "calls"}, indent=2))
        for c in report["calls"]:
            print(f"  - {c['call_id']} [{c['outcome']}]: {c['overall_score']}/100 | regret={c['regret_risk']} | {c['deal_diagnosis']}")
    elif args.cmd == "extract-personas":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        personas = engine.extract_personas(args.target, llm_fn=llm, out_path=args.out)
        print(f"extracted {len(personas)} personas -> {args.out}")
    elif args.cmd == "arena":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        personas = json.load(open(args.personas, encoding="utf-8"))
        playbooks = [(os.path.basename(p), open(p, encoding="utf-8").read()) for p in args.playbooks]
        results = engine.run_arena(playbooks, personas, max_turns=args.turns, seller_llm=llm, buyer_llm=llm, judge_llm=llm)
        if args.json_out:
            _write_text(args.json_out, json.dumps(results, indent=2))
        if args.html_out:
            _write_text(args.html_out, engine.arena_html(results))
            if args.open:
                webbrowser.open("file://" + os.path.abspath(args.html_out))
        for i, r in enumerate(results, 1):
            print(
                f"#{i} {r['playbook']}: score={r['avg_score']}/100 | advance={int(r['advance_rate']*100)}% "
                f"| clean_dq={int(r['clean_dq_rate']*100)}% | regret={r['avg_regret_risk']} | kept=${r['est_kept_revenue']:,}"
            )
    elif args.cmd == "roleplay":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        personas = json.load(open(args.personas, encoding="utf-8"))
        chosen = next((p for p in personas if p["id"] == args.persona_id), personas[0]) if args.persona_id else personas[0]
        pb = open(args.playbook, encoding="utf-8").read() if os.path.exists(args.playbook) else ""
        engine.run_roleplay(chosen, playbook_text=pb, max_turns=args.turns, buyer_llm=llm, judge_llm=llm)


if __name__ == "__main__":
    main(sys.argv[1:])
