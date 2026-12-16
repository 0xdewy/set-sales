"""CSS, vanilla JS, and inline SVG icons for the Closer Co-Pilot Admin UI."""

from __future__ import annotations

ICONS: dict[str, str] = {
    "logo": (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg>'
    ),
    "reports": (
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/>'
        '<rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/></svg>'
    ),
    "setup": (
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>'
        '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>'
    ),
    "team": (
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
        '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>'
    ),
    "approvals": (
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>'
    ),
    "playbooks": (
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>'
    ),
    "ext": (
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'
        '<polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>'
    ),
    "copy": (
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="9" y="9" width="13" height="13" rx="2" ry="2"/>'
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>'
    ),
    "check": (
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="20 6 9 17 4 12"/></svg>'
    ),
    "lock": (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3" y="11" width="18" height="11" rx="2" ry="2"/>'
        '<path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>'
    ),
    "help": (
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/>'
        '<line x1="12" y1="17" x2="12.01" y2="17"/></svg>'
    ),
}

CSS = """
:root{
  --bg:#f8fafc;--card:#ffffff;--surface:#f1f5f9;--ink:#0f172a;--ink2:#334155;--muted:#64748b;
  --line:#e2e8f0;--line-strong:#cbd5e1;
  --accent:#4f46e5;--accent-hover:#4338ca;--accent-soft:#eef2ff;--accent-ink:#3730a3;
  --ok:#15803d;--ok-bg:#dcfce7;--ok-line:#bbf7d0;
  --warn:#b45309;--warn-bg:#fef3c7;--warn-line:#fde68a;
  --err:#b91c1c;--err-bg:#fee2e2;--err-line:#fecaca;
  --shadow:0 1px 2px rgba(15,23,42,.04),0 1px 3px rgba(15,23,42,.06);
  --shadow-lg:0 10px 30px -10px rgba(15,23,42,.12),0 2px 6px rgba(15,23,42,.04);
  --radius:14px;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
  margin:0;color:var(--ink);background:var(--bg);line-height:1.5;
  -webkit-font-smoothing:antialiased;
}
.shell{max-width:1180px;margin:0 auto;padding:20px 20px 64px}
header.topbar{
  position:sticky;top:12px;z-index:20;
  display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;
  background:rgba(255,255,255,.92);backdrop-filter:blur(10px);
  border:1px solid var(--line);border-radius:16px;padding:10px 16px;margin-bottom:22px;
  box-shadow:var(--shadow);
}
.brand{display:flex;align-items:center;gap:10px;text-decoration:none;color:var(--ink)}
.brand-mark{
  width:34px;height:34px;border-radius:10px;
  background:linear-gradient(135deg,#4f46e5,#2563eb);color:#fff;
  display:inline-flex;align-items:center;justify-content:center;
  box-shadow:0 2px 8px rgba(79,70,229,.28);flex-shrink:0;
}
.brand h1{font-size:16px;font-weight:700;margin:0;letter-spacing:-0.02em}
nav{display:flex;flex-wrap:wrap;align-items:center;gap:4px}
nav a{
  display:inline-flex;align-items:center;gap:6px;
  padding:7px 12px;border-radius:10px;text-decoration:none;
  color:var(--ink2);font-weight:500;font-size:13.5px;transition:all .15s ease;
}
nav a:hover{background:var(--surface);color:var(--ink)}
nav a.active{background:var(--ink);color:#fff}
nav a .badge{
  display:inline-flex;align-items:center;justify-content:center;
  min-width:18px;height:18px;padding:0 5px;border-radius:999px;
  font-size:11px;font-weight:700;background:var(--accent);color:#fff;
}
nav a.active .badge{background:#fff;color:var(--ink)}
.dot{width:7px;height:7px;border-radius:999px;display:inline-block;margin-right:6px;vertical-align:middle}
.dot.ok{background:#16a34a}
.dot.warn{background:#d97706}
.card{
  background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
  padding:20px 22px;margin-bottom:16px;box-shadow:var(--shadow);
}
.card.hero{
  background:linear-gradient(135deg,#ffffff 0%,#f5f7ff 100%);
  border-color:#dbe4ff;
}
.card-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:12px}
.card h2{font-size:16px;font-weight:700;margin:0;letter-spacing:-0.015em;display:flex;align-items:center;gap:10px}
.card h3{font-size:14px;font-weight:600;margin:16px 0 8px;color:var(--ink2)}
.step-num{
  width:28px;height:28px;border-radius:9px;flex-shrink:0;
  display:inline-flex;align-items:center;justify-content:center;
  font-size:13px;font-weight:700;background:var(--accent-soft);color:var(--accent);
}
.step-num.done{background:var(--ok-bg);color:var(--ok)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:12px;margin-bottom:18px}
.kpi{
  background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
  padding:16px 18px;box-shadow:var(--shadow);
}
.kpi .label{font-size:11.5px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:0.04em}
.kpi .val{font-size:24px;font-weight:700;margin-top:6px;letter-spacing:-0.02em;font-variant-numeric:tabular-nums}
.kpi.accent .val{color:var(--accent)}
.kpi.ok .val{color:var(--ok)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.between{justify-content:space-between}
.field{display:flex;flex-direction:column;gap:5px}
label{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12.5px;font-weight:600;color:var(--ink2)}
label .hint{font-weight:500;font-size:11.5px;color:var(--muted)}
label .hint.ok{color:var(--ok)}
.input-wrap{position:relative;display:flex;align-items:center}
input,select,textarea{
  width:100%;padding:9px 12px;border:1px solid var(--line-strong);border-radius:10px;
  font:inherit;font-size:14px;background:#fff;color:var(--ink);
  transition:border-color .15s ease,box-shadow .15s ease;
}
input:focus,select:focus,textarea:focus{
  outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(79,70,229,.14);
}
.input-wrap input{padding-right:64px}
.eye-btn{
  position:absolute;right:6px;background:transparent;color:var(--muted);
  border:0;padding:4px 8px;font-size:12px;font-weight:600;border-radius:6px;cursor:pointer;
}
.eye-btn:hover{background:var(--surface);color:var(--ink)}
textarea{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;min-height:340px;line-height:1.5}
textarea.sm{min-height:110px;font-family:inherit}
button,.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  background:var(--ink);color:#fff;border:1px solid transparent;border-radius:10px;
  padding:8.5px 15px;cursor:pointer;font-weight:600;font-size:13.5px;text-decoration:none;
  transition:all .15s ease;line-height:1.2;
}
button:hover,.btn:hover{background:#1e293b;transform:translateY(-0.5px)}
button:active,.btn:active{transform:translateY(0)}
button.primary,.btn.primary{background:var(--accent);color:#fff}
button.primary:hover,.btn.primary:hover{background:var(--accent-hover)}
button.secondary,.btn.secondary{background:#fff;color:var(--ink);border-color:var(--line-strong)}
button.secondary:hover,.btn.secondary:hover{background:var(--surface);border-color:#94a3b8}
button.soft,.btn.soft{background:var(--accent-soft);color:var(--accent-ink);border-color:#c7d2fe}
button.soft:hover,.btn.soft:hover{background:#e0e7ff}
button.danger,.btn.danger{background:#fff;color:var(--err);border-color:var(--err-line)}
button.danger:hover,.btn.danger:hover{background:var(--err-bg)}
button.sm,.btn.sm{padding:6px 11px;font-size:12.5px;border-radius:8px}
button.xs,.btn.xs{padding:4px 9px;font-size:12px;border-radius:7px}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{text-align:left;padding:11px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
th{font-size:11.5px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:0.04em}
tbody tr:hover{background:#f8fafc}
tbody tr:last-child td{border-bottom:0}
.pill{
  display:inline-flex;align-items:center;gap:4px;
  padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;
  background:var(--surface);color:var(--ink2);text-decoration:none;border:1px solid transparent;
}
.pill.ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.pill.warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-line)}
.pill.err{background:var(--err-bg);color:var(--err);border-color:var(--err-line)}
.pill.active{background:var(--ink);color:#fff}
.msg{
  display:flex;align-items:center;gap:10px;
  padding:12px 16px;border-radius:12px;margin-bottom:16px;font-size:13.5px;font-weight:500;
  border:1px solid transparent;
}
.msg.ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.msg.err{background:var(--err-bg);color:var(--err);border-color:var(--err-line)}
.msg.warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-line)}
pre{
  background:#f8fafc;border:1px solid var(--line);padding:14px;border-radius:10px;
  overflow-x:auto;font-size:13px;white-space:pre-wrap;margin:8px 0;line-height:1.55;
}
code{
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;
  background:var(--surface);padding:2px 6px;border-radius:6px;color:var(--ink2);
}
.muted{color:var(--muted);font-size:13.5px}
.sub{color:var(--muted);font-size:13.5px;margin:4px 0 0}
.progress-track{height:8px;background:var(--surface);border-radius:999px;overflow:hidden;margin:12px 0 14px}
.progress-fill{height:100%;background:linear-gradient(90deg,#4f46e5,#16a34a);border-radius:999px;transition:width .3s ease}
.step-chips{display:flex;flex-wrap:wrap;gap:8px}
.step-chip{
  display:inline-flex;align-items:center;gap:7px;padding:6px 12px;border-radius:10px;
  background:#fff;border:1px solid var(--line);text-decoration:none;color:var(--ink);
  font-size:13px;font-weight:500;transition:border-color .15s ease;
}
.step-chip:hover{border-color:var(--accent)}
.step-chip.done{border-color:var(--ok-line);background:#f0fdf4;color:var(--ok)}
.copy-box{
  display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;
  background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:9px 12px;margin:10px 0 14px;
}
.copy-box code{background:transparent;padding:0;font-size:13px;word-break:break-all;color:var(--ink)}
.action-bar{
  display:flex;flex-wrap:wrap;align-items:center;gap:10px;
  margin-top:14px;padding-top:14px;border-top:1px solid var(--line);
}
details.guide{
  margin:10px 0 14px;background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:10px 14px;
}
details.guide summary{
  cursor:pointer;font-weight:600;font-size:13px;color:var(--accent);
  display:inline-flex;align-items:center;gap:6px;list-style:none;
}
details.guide summary::-webkit-details-marker{display:none}
details.guide ol{margin:10px 0 2px;padding-left:20px;font-size:13px;color:var(--ink2)}
details.guide li{margin-bottom:5px}
.presets{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px}
.avatar{
  width:32px;height:32px;border-radius:999px;background:var(--accent-soft);color:var(--accent-ink);
  display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:12px;flex-shrink:0;
}
.person{display:flex;align-items:center;gap:10px}
.login-bg{
  min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;
  background:radial-gradient(circle at top right,#e0e7ff 0%,#f8fafc 48%,#f1f5f9 100%);
}
.login-card{
  width:100%;max-width:410px;background:#fff;border:1px solid var(--line);
  border-radius:18px;padding:28px 28px 24px;box-shadow:var(--shadow-lg);
}
.login-card .brand-mark{width:42px;height:42px;border-radius:12px;margin-bottom:14px}
.login-card h1{font-size:20px;font-weight:700;margin:0 0 6px;letter-spacing:-0.02em}
.empty{text-align:center;padding:28px 16px;color:var(--muted);font-size:13.5px}
@media (max-width:720px){
  .shell{padding:12px 12px 48px}
  header.topbar{position:static}
  .card{padding:16px}
}
"""

APP_JS = """
document.addEventListener("click", async (e) => {
  const copyBtn = e.target.closest("[data-copy]");
  if (copyBtn) {
    const val = copyBtn.getAttribute("data-copy");
    try {
      await navigator.clipboard.writeText(val);
      const prev = copyBtn.textContent;
      copyBtn.textContent = "Copied!";
      setTimeout(() => { copyBtn.textContent = prev; }, 1800);
    } catch (_) {
      window.prompt("Copy this value:", val);
    }
    return;
  }

  const eyeBtn = e.target.closest("[data-toggle-pw]");
  if (eyeBtn) {
    const wrap = eyeBtn.closest(".input-wrap");
    const inp = wrap && wrap.querySelector("input");
    if (inp) {
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      eyeBtn.textContent = show ? "Hide" : "Show";
    }
    return;
  }

  const preset = e.target.closest("[data-ai-preset]");
  if (preset) {
    const form = preset.closest(".card").querySelector("form");
    if (!form) return;
    const setVal = (name, val) => {
      const el = form.querySelector(`[name="${name}"]`);
      if (el) el.value = val;
    };
    setVal("llm_provider", preset.getAttribute("data-provider") || "openai");
    setVal("llm_base_url", preset.getAttribute("data-base-url") || "");
    setVal("llm_model_closer", preset.getAttribute("data-closer") || "");
    setVal("llm_model_pm", preset.getAttribute("data-pm") || "");
    document.querySelectorAll("[data-ai-preset]").forEach((b) => b.classList.remove("primary"));
    preset.classList.add("primary");
    const keyInput = form.querySelector('[name="llm_api_key"]');
    if (keyInput) keyInput.focus();
  }
});

document.addEventListener("submit", (e) => {
  const btn = e.submitter || e.target.querySelector('button[type="submit"]');
  if (btn && btn.getAttribute("data-busy")) {
    btn.textContent = btn.getAttribute("data-busy");
  }
});
"""
