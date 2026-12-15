"""Self-contained release brief exports. Only the public decision fields leave Studio."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from html import escape
from typing import Any

from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse

from .release_api import ReviewStore
from .workspace import Identity, StudioSettings

_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
_VERDICTS = {
    "HOLD": "Hold",
    "ELIGIBLE": "Eligible for review",
    "INSUFFICIENT": "Insufficient evidence",
}
_SOURCES = {
    "fixture": "Synthetic example",
    "live": "Live snapshot",
    "recorded": "Recorded snapshot",
    "replay": "Unverified replay",
}

_CSS = """
*{box-sizing:border-box}
:root{font:15px/1.48 -apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;
 color:#24243a;background:#f2f2f9;--muted:#605f75;--line:#e2e0ec}
body,h1,h2,p,figure,dl,dd{margin:0}
body{padding:32px 16px}
main{max-width:860px;margin:auto;padding:35px 42px;background:white;border-radius:14px;
 box-shadow:0 8px 40px #2b1d5c0d;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
header,figcaption,.arm,.ledger,.brand,.headline{display:flex;align-items:center;gap:12px}
header,figcaption,.headline{justify-content:space-between}
header{padding-bottom:21px;border-bottom:1px solid var(--line)}
.brand{font-size:1.1rem;letter-spacing:-.04em;font-weight:700;gap:8px}
.mark{width:25px;height:25px;position:relative}
.mark:before,.mark:after{content:"";position:absolute;inset:7px 0;transform:rotate(45deg);
 border:2px solid #7253d0;border-radius:100%}
.mark:after{transform:rotate(-45deg)}
small,dt,.cap,.source{font-size:.74rem;font-weight:650;letter-spacing:.075em;
 text-transform:uppercase;color:var(--muted)}
.source{background:#f2effc;color:#614697;padding:5px 10px;border-radius:6px}
.headline{padding:20px 0 15px;align-items:baseline;flex-wrap:wrap;gap:5px}
h1{font-size:1.7rem;letter-spacing:-.04em;line-height:1.15}
h2,figcaption{font-size:1.06rem;font-weight:700;letter-spacing:-.025em}
.hero,.grid{display:grid;grid-template-columns:1.55fr 1fr;gap:27px}
.hero{--signal:#ffbb96;color:white;padding:24px 26px;background:linear-gradient(120deg,#201c36,#39335e);
 border-radius:12px;align-items:center}
.hero.eligible{--signal:#97ebcf}
.hero.insufficient{--signal:#ffe0a0}
.hero small{color:var(--signal)}
.hero h2{font-size:1.85rem;line-height:1.14;margin:5px 0 9px;letter-spacing:-.045em}
.hero p{font-size:.94rem;color:#ece9fd}
.signal{border-left:1px solid #ffffff40;padding-left:24px}
.signal b{font-size:2.1rem;display:block;line-height:1.2;letter-spacing:-.05em;color:var(--signal)}
.signal p{margin-top:5px}
.meta{display:grid;grid-template-columns:1fr 1.45fr 1fr;gap:12px;padding:17px 0}
dd{font-size:.9rem;font-weight:550;margin-top:4px}
figure{border:1px solid var(--line);border-radius:11px;padding:17px 20px}
.arm{margin:14px 0;gap:14px;font-size:.9rem}
.arm b{width:58px}
.arm strong{width:70px;text-align:right}
.arm span{width:148px;font-size:.85rem;text-align:right;color:var(--muted)}
.track{flex:1;background:#eeecf5;border-radius:4px;position:relative;height:13px}
.fill{background:#7661c8;height:100%;border-radius:4px}
.control{background:#ada3d7}
.marker{position:absolute;top:-4px;height:21px;border-left:2px dashed #713d1c}
.note,footer,.sub,.ledger{font-size:.83rem;color:var(--muted)}
.note{border-top:1px solid var(--line);padding-top:10px}
.grid{grid-template-columns:1fr 1fr;padding:19px 0}
article p{margin-top:6px;font-size:.93rem}
article{min-width:0}
.sub{margin-top:5px}
.ledger{gap:6px 12px;flex-wrap:wrap;border-block:1px solid var(--line);padding:12px 0}
.ledger b{color:#35314a}
.ledger code{margin-left:auto}
footer{padding-top:16px}
footer p+p{margin-top:5px}
code{font-size:.8rem;color:#38354d;word-break:break-all}
.history{background:#fff2de;padding:9px 12px;color:#753f0a;font-size:.9rem;margin-bottom:14px}
@media screen and (max-width:680px){
 body{padding:0}main{padding:22px 17px;border-radius:0}
 .hero,.meta,.grid{grid-template-columns:1fr;gap:14px}
 .hero{padding:20px}.signal{padding:12px 0 0;border:0;border-top:1px solid #ffffff40}
 .signal b{font-size:1.65rem}.meta>div{display:flex;justify-content:space-between;gap:12px}
 dd{text-align:right;margin:0}
 .arm{flex-wrap:wrap;gap:5px 10px}.arm span{width:100%}.arm strong{width:auto}
 header{flex-wrap:wrap;gap:5px}
 .ledger code{margin:0}figure{padding:15px}
}
@page{margin:14mm}
@media print{
 :root{font-size:12px;background:white}
 body,main{padding:0;max-width:none;box-shadow:none}
 header{padding-bottom:14px}.headline{padding:15px 0 12px}
 .hero{padding:16px 19px;border:1px solid #4f3e90}
 .hero,.hero h2,.hero small,.hero p,.signal b{background:white;color:#201c36}
 .signal{border-color:#c8bfea}.signal b{color:#55399f}
 .meta,.grid{padding:14px 0}figure{padding:13px 15px}.arm{margin:10px 0}
 .fill,.track{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 .hero,figure,.ledger,article,footer,.meta,.history{break-inside:avoid}
 .headline{break-after:avoid}
 footer{padding-top:12px}
}
"""


def _utc(value: float | str | None) -> str:
    if value is None:
        return "Unspecified"
    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        else:
            stamp = datetime.fromtimestamp(value, timezone.utc)
        return stamp.strftime("%d %b %Y, %H:%M")
    except (ValueError, OverflowError, OSError):
        return "Unavailable"


def _change(value: float | None, places: int = 2) -> str:
    if value is None:
        return "Unknown"
    if value and not round(value, places):
        return f"{value:+.3g} pp"
    return f"{value:+.{places}f} pp"


def _chart(e: dict, metrics: dict, rule: dict) -> str:
    before, after = metrics["control_pct"], metrics["canary_pct"]
    threshold = before + rule["max_delta_pp"] if before is not None else None
    scale = max(before or 0, after or 0, threshold or 0, 0.01) * 1.08
    marker = ""
    summary = "The control rate is unavailable."
    if threshold is not None:
        marker = f'<div class="marker" style="left:{100 * threshold / scale:.3f}%"></div>'
        summary = f"Dashed line at {threshold:.2f}% marks the control rate plus {rule['max_delta_pp']:g} percentage points."

    def bar(key: str, rate: float | None) -> str:
        counts = e.get(key)
        value = f"{rate:.2f}%" if rate is not None else "Unknown"
        observed = f"{counts['errors']:,} / {counts['requests']:,}" if counts else "No counts"
        width = 100 * (rate or 0) / scale
        return f"""<div class="arm"><b>{key.title()}</b>
<div aria-hidden="true" class="track"><div class="fill {key}" style="width:{width:.3f}%"></div>{marker}</div>
<strong>{value}</strong><span>{observed}</span></div>"""

    overall = metrics["overall_delta_pp"]
    context = (
        f"The change across all traffic was {_change(overall, 3)}."
        if overall is not None
        else "The change across all traffic is unavailable."
    )
    return f"""<figure><figcaption>Cohort error rate<small>Errors / requests</small></figcaption>

{bar("control", before)}{bar("canary", after)}
<p class="note">{summary} {context}</p>
</figure>"""


def _sandbox(rows: list[dict], safe: Callable[[str], str]) -> str:
    if not rows:
        return '<div class="ledger"><b>Sandbox issues</b>No proposals for this version.</div>'
    latest = rows[0]
    status = latest["status"]
    receipt = ""
    if status == "completed" and latest["receipt"]:
        receipt = f"<code>{safe(latest['receipt'])}</code>"
    elif status in {"dispatching", "unknown"}:
        receipt = "Recover the receipt in Studio before taking action."
    elif status in {"approved", "pending"}:
        receipt = f"Expires {_utc(latest['expires_at'])} UTC"
    total = len(rows)
    return f"""<div class="ledger"><b>Sandbox issues</b>
{total} proposal{"s" if total != 1 else ""} · Latest {safe(status)} {receipt}</div>"""


def _render(
    item: dict,
    parent: dict | None,
    approvals: list[dict],
    settings: StudioSettings,
    now: float,
) -> str:
    def safe(text: str) -> str:
        return escape(settings.redact(text))

    e, metrics, rule = item["evidence"], item["metrics"], item["policy"]
    source = _SOURCES.get(e["source"], "Unknown source")
    title = safe(e["release"])
    state = item["verdict"]
    accent = {"ELIGIBLE": "eligible", "INSUFFICIENT": "insufficient"}.get(state, "hold")
    guidance = "Recommendation"
    ci = e["ci"].title() if e.get("ci_sha") == e["sha"] else "Unverified"
    disclaimer = ""
    if e["source"] == "replay":
        guidance = "Replay result"
        if state == "ELIGIBLE":
            accent = "insufficient"
        disclaimer = '<p class="history">This calculation uses imported data. Verify the checks and counts against their sources before considering a release.</p>'
        ci = f"{ci} (reported)"
    history = ""
    if item["superseded"]:
        history = '<p class="history"><b>Superseded version.</b> Consult the latest review before acting.</p>'
    revision = "Original review"
    if item["parent_id"]:
        prior = safe(parent["title"]) if parent else "Previous version outside retention"
        revision = f"Previous review · {prior} · <code>{safe(item['parent_id'])}</code>"
        if item.get("reason_for_change"):
            revision += f"<br>{safe(item['reason_for_change'])}"

    decision = item["decision"]
    human = "Awaiting review"
    comment = "The release owner makes the final decision."
    if decision:
        human = _VERDICTS.get(decision["verdict"], "Unavailable")
        comment = (
            f'{safe(decision["reason"])}<br><span class="sub">{_utc(decision["at"])} UTC</span>'
        )
    action = "Consult the latest version." if history else safe(item["next_action"])
    window = f"{_utc(e['window_start'])} – {_utc(e['window_end'])}"
    due = _utc(e.get("decision_due"))
    match = "matched" if e["matched"] else "unmatched"
    quality = "complete" if e["complete"] else "incomplete"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Release brief</title><style>{_CSS}</style></head>
<body><main>
<header><div class="brand"><i aria-hidden="true" class="mark"></i>AetherAgents</div>
<span class="source">{source}</span></header>
<div class="headline"><h1>{title}</h1><small>Release brief · All times UTC</small></div>
{history}{disclaimer}
<section class="hero {accent}"><div><small>{guidance} · Policy {safe(rule["version"])}</small>
<h2>{safe(item["title"])}</h2><p>{safe(item["reason"])}</p></div>
<div class="signal"><b>{_change(metrics["delta_pp"])}</b>
<p>{safe(e["cohort"])} · Error rate change</p></div></section>
<dl class="meta">
<div><dt>Owner</dt><dd>{safe(e["owner"])}</dd></div>
<div><dt>Evidence captured</dt><dd>{_utc(e["captured_at"])}</dd></div>
<div><dt>Decision due</dt><dd>{due}</dd></div>
</dl>
{_chart(e, metrics, rule)}
<section class="grid"><article><small>Policy guidance</small><p>{action}</p>
<p class="sub">Commit checks · {safe(ci)}<br>Rollout · {e["rollout_pct"]:g}%</p></article>
<article><small>Human decision</small><h2>{human}</h2><p>{comment}</p></article></section>
{_sandbox(approvals, safe)}
<footer>
<p><b>Observation window</b> · {window} · {match.capitalize()} cohorts · {quality.capitalize()} window</p>
<p>At capture, the window was {metrics["age_minutes"]:.2f} minutes old. Policy requires at least {rule["min_requests"]:,} requests per arm and a window no older than {rule["max_age_minutes"]} minutes.</p>
<p>Query · {safe(e["query_revision"])} &nbsp; Commit · <code>{safe(e["sha"])}</code></p>
<p>Review · <code>{safe(item["id"])}</code> &nbsp; Saved · {_utc(item["created"])}</p>
<p>{revision}</p>
<p>Evidence digest · <code>{safe(item["digest"])}</code></p>
<p>Exported {_utc(now)} UTC. This snapshot cannot authorize deployment. Rates are rounded for display. Changes are measured in percentage points (pp).</p>
</footer>
</main></body></html>"""


def mount_briefs(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    """Attach an authenticated, read-only download for retained release reviews."""
    viewer = Depends(authorize("viewer"))

    @app.get("/studio/api/reviews/{rid}/brief", response_class=HTMLResponse)
    def brief(rid: str, who: Identity = viewer) -> HTMLResponse:
        # Read the decision, lineage and delivery state from one database snapshot.
        # Never send the ticket payload or trigger delivery by looking up a receipt.
        now = time.time()
        cutoff = now - settings.retention_days * 86400
        with settings.connect() as db:
            db.execute("BEGIN")
            query = """SELECT * FROM reviews WHERE workspace=? AND id=?
                       AND created>=? AND result IS NOT NULL"""
            row = db.execute(query, (who.workspace, rid, cutoff)).fetchone()
            if row is None:
                raise HTTPException(404, "Review unavailable.")
            item = ReviewStore.expand(row)
            parent = None
            if item["parent_id"]:
                previous = db.execute(query, (who.workspace, item["parent_id"], cutoff)).fetchone()
                if previous:
                    parent = ReviewStore.expand(previous)
            rows = db.execute(
                """SELECT status, receipt, expires_at FROM studio_approvals
                   WHERE workspace=? AND review_id=? ORDER BY created_at DESC, rowid DESC""",
                (who.workspace, rid),
            )
            approvals = [dict(row) for row in rows]
        for proposal in approvals:
            if proposal["status"] in {"pending", "approved"} and proposal["expires_at"] <= now:
                proposal["status"] = "expired"
        return HTMLResponse(
            _render(item, parent, approvals, settings, now),
            headers={
                "Content-Disposition": f'attachment; filename="release-{item["id"]}.html"',
                "Cache-Control": "no-store",
                "Content-Security-Policy": _CSP + "; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )
