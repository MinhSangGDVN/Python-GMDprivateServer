from __future__ import annotations

import html
from contextvars import ContextVar, Token

from fastapi.responses import HTMLResponse

from .config import settings

_DASHBOARD_CONTEXT: ContextVar[dict[str, bool] | None] = ContextVar(
    "dashboard_context", default=None
)

_NAVIGATION = (
    ("Overview", "/dashboard/"),
    ("Levels", "/dashboard/levels.php"),
    ("Downloads", "/dashboard/downloads"),
    ("Accounts", "/dashboard/accounts.php"),
    ("Register", "/dashboard/account/register.php"),
    ("Daily history", "/dashboard/stats/dailyTable.php"),
    ("Map packs", "/dashboard/stats/packTable.php"),
    ("Gauntlets", "/dashboard/stats/gauntletTable.php"),
    ("Gauntlets manager", "/dashboard/gauntlets/manage"),
    ("Statistics", "/tools/stats/stats.php"),
    ("Moderation", "/control/moderation"),
    ("Tools", "/tools/"),
    ("Control panel", "/control/"),
)

_STYLES = """
:root{color-scheme:light dark;--page:#f7f8fa;--surface:#fff;--line:#e1e4e8;
--text:#20242a;--muted:#69717d;--accent:#2563eb;--accent-hover:#1d4ed8;
font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
*{box-sizing:border-box}
body{min-height:100vh;margin:0;background:var(--page);color:var(--text);font-size:14px;line-height:1.55}
a{color:var(--accent);text-decoration:none}
a:hover{color:var(--accent-hover);text-decoration:underline}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{
outline:2px solid var(--accent);outline-offset:2px}
.site-header{border-bottom:1px solid var(--line);background:var(--surface)}
.header-inner{max-width:1240px;min-height:62px;margin:auto;padding:12px 24px;display:flex;
align-items:center;gap:26px}
.brand{display:flex;align-items:center;gap:10px;color:var(--text);font-size:14px;
font-weight:650;white-space:nowrap}
.brand:hover{text-decoration:none}
.brand-logo{width:32px;height:32px;object-fit:contain}
.site-nav{display:flex;align-items:center;gap:3px;flex-wrap:wrap}
.site-nav a{padding:7px 9px;border-radius:6px;color:var(--muted);font-size:13px}
.site-nav a:hover,.site-nav a:focus-visible{background:#f0f2f5;color:var(--text);text-decoration:none}
main{max-width:1240px;margin:0 auto;padding:32px 24px 56px}
.page-heading{margin:0 0 22px}
.eyebrow{margin:0 0 4px;color:var(--muted);font-size:11px;font-weight:600;
letter-spacing:.08em;text-transform:uppercase}
h1{margin:0;font-size:clamp(25px,3vw,34px);font-weight:650;line-height:1.2;letter-spacing:-.03em}
h2{margin:24px 0 12px;font-size:17px;font-weight:620;letter-spacing:-.015em}
p{color:var(--muted)}
.panel,.tool-card,.metric-card{border:1px solid var(--line);border-radius:7px;background:var(--surface)}
.panel{padding:16px;margin:16px 0}
.panel>h2:first-child{margin-top:0}
.metric-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:18px 0}
.metric-card{padding:14px 16px}
.metric-label{display:block;color:var(--muted);font-size:11px;font-weight:600;
letter-spacing:.06em;text-transform:uppercase}
.metric-value{display:block;margin-top:5px;font:600 26px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace;
font-variant-numeric:tabular-nums;letter-spacing:-.03em}
.activity-list{display:grid;gap:9px}
.activity-item{display:grid;grid-template-columns:minmax(120px,180px) minmax(100px,1fr) 54px;
gap:12px;align-items:center}
.activity-label,.activity-count{font-size:12px;color:var(--muted)}
.activity-count{text-align:right;color:var(--text);font-variant-numeric:tabular-nums;
font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
.activity-track{height:6px;overflow:hidden;border-radius:3px;background:#e8ebef}
.activity-track span{display:block;height:100%;border-radius:inherit;background:var(--accent)}
.quick-links,.tool-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:0 16px}
.quick-link,.tool-card{display:block;padding:12px 2px;border:0;border-bottom:1px solid var(--line);
border-radius:0;background:transparent;color:var(--text)}
.quick-link:hover,.tool-card:hover{color:var(--accent);text-decoration:none}
.quick-link strong,.tool-card strong{display:block;margin-bottom:2px;font-weight:620}
.quick-link span,.tool-card span{color:var(--muted);font-size:12px}
.download-list{margin:0;padding:0;list-style:none}
.download-row{display:flex;align-items:center;justify-content:space-between;gap:12px;
padding:10px 0;border-bottom:1px solid var(--line)}
.download-row:last-child{border-bottom:0}
.download-status{color:var(--muted);font-size:12px}
.table-wrap{width:100%;overflow-x:auto;border:1px solid var(--line);border-radius:6px}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{padding:9px 11px;text-align:left;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-size:10px;font-weight:650;letter-spacing:.06em;text-transform:uppercase}
td{color:var(--text)}tbody tr:last-child td{border-bottom:0}
tbody tr:hover{background:#f7f8fa}
details{min-width:120px}summary{cursor:pointer;color:var(--accent);font-weight:600}
details table{margin-top:8px;min-width:540px}
form{margin:12px 0}.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));
gap:14px;max-width:850px}
label{display:grid;gap:6px;color:var(--muted);font-size:12px;font-weight:600}
input,select,textarea{width:100%;min-height:38px;padding:8px 10px;border:1px solid #c9cfd7;
border-radius:6px;background:var(--surface);color:var(--text);font:inherit}
input[type=color]{padding:3px}
.status-pill{display:inline-flex;padding:2px 8px;border-radius:999px;font-size:10px;font-weight:650}
.status-pill.active{background:#e8f5ed;color:#176b37}
.status-pill.inactive{background:#fdecee;color:#a52a38}
button,.button{display:inline-flex;align-items:center;justify-content:center;min-height:38px;
padding:7px 13px;border:1px solid var(--accent);border-radius:6px;background:var(--accent);
color:#fff;font:inherit;font-size:12px;font-weight:620;cursor:pointer}
button:hover,.button:hover{border-color:var(--accent-hover);background:var(--accent-hover);
color:#fff;text-decoration:none}
button:active,.button:active{transform:translateY(1px)}
button:disabled,.button[aria-disabled=true]{opacity:.55;pointer-events:none}
.form-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.notice{border-left:3px solid var(--accent)}
.notice p{margin:0;color:var(--text)}
.warning{border-left-color:#b7791f}
.pagination{display:flex;justify-content:space-between;align-items:center;gap:12px;margin:16px 0;color:var(--muted)}
pre{max-width:100%;overflow:auto;padding:12px;border:1px solid var(--line);border-radius:6px;background:var(--page)}
@media(prefers-color-scheme:dark){
:root{--page:#111315;--surface:#191c1f;--line:#30353a;--text:#e7e9eb;--muted:#a0a7af}
.site-nav a:hover,.site-nav a:focus-visible,tbody tr:hover{background:#22262a}
.activity-track{background:#30353a}
input,select,textarea{border-color:#454c53}
.status-pill.active{background:#193627;color:#8bd5a5}
.status-pill.inactive{background:#3a2024;color:#f2a0a8}
}
@media(max-width:760px){
.header-inner{align-items:flex-start;flex-direction:column;gap:8px;padding:12px 16px}
.site-nav{gap:2px}.site-nav a{padding:6px 8px}
main{padding:24px 16px 40px}.panel{padding:12px}
.activity-item{grid-template-columns:minmax(90px,120px) minmax(50px,1fr) 38px;gap:8px}
}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{scroll-behavior:auto!important;transition:none!important}}
"""


def set_dashboard_context(context: dict[str, bool]) -> Token[dict[str, bool] | None]:
    return _DASHBOARD_CONTEXT.set(context)


def reset_dashboard_context(token: Token[dict[str, bool] | None]) -> None:
    _DASHBOARD_CONTEXT.reset(token)


def dashboard_context() -> dict[str, bool]:
    return _DASHBOARD_CONTEXT.get() or {}


def visible_dashboard_link(path: str) -> bool:
    context = dashboard_context()
    is_logged_in = context.get("authenticated", False)
    if path == "/dashboard/account/register.php":
        return not is_logged_in
    if path in {"/dashboard/login/login.php", "/control/login"}:
        return not is_logged_in
    if path in {"/dashboard/login/logout.php", "/control/logout"}:
        return is_logged_in
    if path == "/dashboard/accounts.php":
        return context.get("can_manage_accounts", False)
    if path == "/dashboard/downloads":
        return True
    if path == "/dashboard/gauntlets/manage":
        return context.get("can_manage_gauntlets", False)
    if path == "/control/moderation":
        return context.get("can_moderate", False)
    if path == "/tools/":
        return context.get("can_use_tools", False)
    if path == "/control/":
        return context.get("can_open_control", False)
    return True


def dashboard_page(
    title: str,
    body: str,
    navigation: tuple[tuple[str, str], ...] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    context = dashboard_context()
    is_logged_in = context.get("authenticated", False)
    entries = [
        (label, path)
        for label, path in (navigation or _NAVIGATION)
        if visible_dashboard_link(path)
        and not (
            is_logged_in
            and (
                path in {"/dashboard/account/register.php", "/dashboard/login/login.php", "/control/login"}
            )
        )
        and not (
            not is_logged_in
            and path in {"/dashboard/login/logout.php", "/control/logout"}
        )
    ]
    auth_path = "/control/logout" if is_logged_in else "/dashboard/login/login.php"
    auth_label = "Log out" if is_logged_in else "Log in"
    auth_paths = (
        {"/control/logout", "/dashboard/login/logout.php"}
        if is_logged_in
        else {"/dashboard/login/login.php", "/control/login"}
    )
    if not any(path in auth_paths for _, path in entries):
        entries.append((auth_label, auth_path))
    links = "".join(
        f'<a href="{html.escape(path, quote=True)}">{html.escape(label)}</a>'
        for label, path in entries
    )
    server_name = html.escape(settings.gdps_name)
    safe_title = html.escape(title.replace("GDPS", settings.gdps_name))
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{safe_title} · {server_name}</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<style>{_STYLES}</style></head><body>"
        "<header class='site-header'><div class='header-inner'>"
        "<a class='brand' href='/dashboard/'>"
        "<img class='brand-logo' src='/logo.png' alt=''>"
        f"{server_name} <span>Dashboard</span></a>"
        f"<nav class='site-nav' aria-label='Main navigation'>{links}</nav></div></header>"
        f"<main><header class='page-heading'><p class='eyebrow'>{server_name} · Geometry Dash Private Server</p>"
        f"<h1>{safe_title}</h1></header>{body}</main></body></html>",
        status_code=status_code,
    )
