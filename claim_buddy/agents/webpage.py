"""Shared read-only HTML shell for the Underwriting and Finance Agents' own dashboards.

Each A2A agent server (agents/underwriting_agent/a2a_server.py, agents/finance_agent/a2a_server.py)
serves a /dashboard page on its own port, independent of the desk: what it has decided, over A2A,
with no separate business logic. The desk (ui/desk.py) still drives the Claim Agent and every action
a policyholder, workshop or finance officer takes; these pages are for watching, not acting.
"""

from __future__ import annotations

import html
from typing import Any

NAV = (("All agents", "http://127.0.0.1:8400/all"), ("Claim desk", "http://127.0.0.1:8400/"), ("Underwriting Agent", "http://127.0.0.1:8301/dashboard"),
       ("Finance Agent", "http://127.0.0.1:8302/dashboard"))

CSS = """
html.framed header{display:none}html.framed main{padding:12px 16px}
body{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f5f6f8;color:#1d2330}
header{background:#1d2330;color:#fff;padding:14px 28px;display:flex;gap:18px;align-items:baseline;flex-wrap:wrap}
header a{color:#cfd6e6;text-decoration:none}header a.current{color:#fff;font-weight:700}
main{max-width:1180px;margin:0 auto;padding:20px 28px}section{background:#fff;border:1px solid #dde1e8;
border-radius:8px;padding:16px 20px;margin:0 0 16px}h1{font-size:22px;margin:4px 0 12px}
h2{font-size:16px;margin:0 0 10px}table{border-collapse:collapse;width:100%}
td,th{text-align:left;padding:5px 8px;border-bottom:1px solid #eceef2;vertical-align:top;font-size:14px}
th{color:#5b6475;font-weight:600}.pill{display:inline-block;padding:1px 9px;border-radius:10px;background:#e8ecf5;
font-size:13px}.muted{color:#6b7385;font-size:13px}.err{color:#a33;font-weight:600}
.stat{display:inline-block;margin:0 22px 0 0}.stat b{font-size:22px;display:block}
pre{white-space:pre-wrap;margin:0;font:inherit;font-size:13px}
.officer-pay{margin-top:12px;padding:10px 12px;background:#fbf6e9;border:1px solid #ecdcae;border-radius:6px}
.officer-pay input{padding:4px 6px;margin:2px 4px 2px 0}.officer-pay button{padding:4px 12px}
"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def page(title: str, body: str, current: str) -> str:
    nav = "".join(f"<a href='{esc(url)}'{' class=\"current\"' if name == current else ''}>{esc(name)}</a>"
                 for name, url in NAV)
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{esc(title)}</title>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<style>{CSS}{LOG_CSS}</style></head>"
            f"<body><script>if(window.top!==window.self)document.documentElement.className='framed'</script><header>{nav}<span class='muted' style='color:#aab'>· synthetic data · "
            f"refreshes every 5s (paused while a message is open or a form is being filled)</span></header><main>{body}</main>"
            f"<script>setInterval(function(){{var a=document.activeElement,typed=[].some.call(document.querySelectorAll('form input:not([type=hidden])'),function(i){{return i.value}});if(!document.querySelector('details[open]')&&!typed&&!(a&&/INPUT|TEXTAREA|SELECT/.test(a.tagName)))location.reload()}},5000)"
            f"</script></body></html>")


LOG_CSS = """
.convo td{font-size:13px}.convo .who{white-space:nowrap}.convo .arrow{color:#6b7385;padding:0 4px}
.chan{display:inline-block;padding:0 7px;border-radius:9px;font-size:12px;font-weight:600}
.chan-A2A{background:#e6e0f7;color:#4b2e9a}.chan-MCP{background:#e1eef8;color:#1d5d8f}
.kind-reply td:first-child{border-left:3px solid #1d6b52}.kind-request td:first-child{border-left:3px solid #9aa3b5}
.kind-error td:first-child{border-left:3px solid #a33}.kind-error .sum{color:#a33}
.convo details summary{cursor:pointer;color:#5b6475;font-size:12px}
.convo pre{background:#f5f6f8;border:1px solid #eceef2;border-radius:6px;padding:6px 8px;max-height:280px;overflow:auto;
font:12px/1.4 ui-monospace,monospace}
"""


def conversation_html(entries: list[dict[str, Any]], title: str = "Conversation log", empty: str = "") -> str:
    """Messages this process sent and received, newest first: A2A with other agents, MCP with tool servers."""
    if not entries:
        return (f"<section><h2>{esc(title)}</h2><p class='muted'>{esc(empty or 'No messages yet.')}</p></section>")
    rows = []
    for e in reversed(entries):
        rows.append(
            f"<tr class='kind-{esc(e['kind'])}'><td class='muted'>{esc(e['at'])}</td><td>{esc(e.get('claim_id') or '')}</td>"
            f"<td class='who'>{esc(e['sender'])}<span class='arrow'>&rarr;</span>{esc(e['receiver'])}</td>"
            f"<td><span class='chan chan-{esc(e['channel'])}'>{esc(e['channel'])}</span> "
            f"<span class='muted'>{esc(e['kind'])}</span></td>"
            f"<td><b>{esc(e['subject'])}</b> <span class='sum'>{esc(e['summary'])}</span>"
            f"<details><summary>full message</summary><pre>{esc(e['detail'])}</pre></details></td></tr>")
    return (f"<section class='convo'><h2>{esc(title)} ({len(entries)})</h2>"
            "<p class='muted'>Newest first. A2A = agent to agent; MCP = agent to tool server. Polling reads are "
            "left out. Kept in memory only, so a restart clears it.</p>"
            "<table><tr><th>Time</th><th>Claim</th><th>From &rarr; to</th><th>Channel</th><th>Message</th></tr>"
            + "".join(rows) + "</table></section>")
