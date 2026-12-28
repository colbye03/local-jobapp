"""Northstar's phone and installed-app presentation layer.

It adds a native-feeling shell (top bar, bottom tab bar, "More" sheet, filter chips, full-screen posting detail,
card-style tables, toasts and an offline notice) around the *same* server-rendered page. There is no second
frontend, API, database or business logic: every control still drives the existing elements and routes, so
authentication, CSRF and no-store behaviour are exactly those of the desktop workspace.

Desktop is unchanged by construction: every rule that alters layout sits inside a phone/tablet media query, the
chrome is ``display:none`` otherwise, and the script does nothing visible above the phone breakpoint. The only
code that runs everywhere is the service-worker registration (see pwa.py) and a few passive helpers.

Nothing here stores private data: no localStorage/IndexedDB/Cache writes other than the existing theme choice.
"""

import pwa

PHONE_QUERY = "(max-width: 850px)"

ICONS = {
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
    "saved": '<path d="M6.5 3.5h11v17l-5.5-4-5.5 4z"/>',
    "pipeline": '<rect x="3.5" y="4" width="5" height="16" rx="1.6"/><rect x="10" y="4" width="5" height="10" rx="1.6"/>'
                '<rect x="16.5" y="4" width="4" height="13" rx="1.6"/>',
    "chat": '<path d="M4.5 5.5h15v11h-9l-4.5 3.5v-3.5h-1.5z"/>',
    "more": '<circle cx="5.5" cy="12" r="1.6" fill="currentColor"/><circle cx="12" cy="12" r="1.6" fill="currentColor"/>'
            '<circle cx="18.5" cy="12" r="1.6" fill="currentColor"/>',
    "refresh": '<path d="M19.5 12a7.5 7.5 0 1 1-2.4-5.5"/><path d="M19.5 4.5v4.2h-4.2"/>',
    "back": '<path d="m14.5 5-7 7 7 7"/>',
}


def icon(name):
    return (f'<svg class="m-svg" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" '
            f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'
            f'{ICONS[name]}</svg>')


def chrome(watchlist_count=0):
    """The phone shell. Hidden by CSS above the phone breakpoint; the script wires it to the existing page."""
    badge = (f'<span class="m-badge" data-count="{int(watchlist_count)}">{int(watchlist_count)}</span>'
             if watchlist_count else '<span class="m-badge" hidden></span>')
    return f"""<div id="m-chrome">
<header class="m-top"><div class="m-appbar"><span class="brand-mark" aria-hidden="true"></span>
<div class="m-title"><strong id="m-title">Search desk</strong><small id="m-subtitle"></small></div>
<button type="button" class="m-icon" id="m-refresh" aria-label="Refresh">{icon("refresh")}</button></div>
<div class="m-banner" id="m-banner" role="status" aria-live="polite" hidden></div></header>
<nav class="m-tabbar" aria-label="Primary">
<button type="button" class="m-tab" data-view="jobs">{icon("search")}<span>Search</span></button>
<button type="button" class="m-tab" data-view="watchlist">{icon("saved")}<span>Saved</span>{badge}</button>
<button type="button" class="m-tab" data-view="pipeline">{icon("pipeline")}<span>Pipeline</span></button>
<button type="button" class="m-tab" data-view="chat">{icon("chat")}<span>Chat</span></button>
<button type="button" class="m-tab" id="m-more-tab" aria-haspopup="dialog" aria-expanded="false" aria-controls="m-more">{icon("more")}<span>More</span></button>
</nav>
<div class="m-backdrop" id="m-backdrop" hidden></div>
<section class="m-sheet" id="m-more" role="dialog" aria-modal="true" aria-labelledby="m-more-title" hidden>
<div class="m-grabber" aria-hidden="true"></div>
<div class="m-sheet-head"><h2 id="m-more-title">More</h2><button type="button" class="m-close" id="m-more-close">Done</button></div>
<nav class="m-menu" id="m-menu" aria-label="More sections"></nav>
<div class="m-actions">
<button type="button" id="m-theme"></button>
<button type="button" id="m-run">Run a search cycle now</button>
<button type="button" id="m-install" hidden>Install Northstar on this device</button>
<p class="m-hint" id="m-ios-hint" hidden>To install on iPhone or iPad: tap the Share button in Safari, then <strong>Add to Home Screen</strong>.</p>
<button type="button" id="m-signout" class="m-danger">Sign out of this device</button>
</div>
<p class="m-privacy">Your job data, résumés, chat and approvals stay on your mini PC. This device keeps no copy of them, so Northstar shows nothing while offline.</p>
</section>
<div class="m-toast" id="m-toast" role="status" aria-live="polite" hidden></div>
</div>"""


STYLE = r"""
/* ---- Mobile and installed-app presentation (see mobile_ui.py). Desktop rules above are untouched. ---- */
#m-chrome,.m-detail-bar,.m-chips,.m-filter-more,.m-chip-caption{display:none}
/* The dashboard's own button:not(.nav button) rule is more specific than one class, so double the class. */
.m-manage-toggle.m-manage-toggle{display:none}
.filters .m-filter-toggle{display:none}
.m-searchrow{display:contents}
@media (pointer:coarse) and (min-width:851px){
  .button,button:not(.nav button),.toolbar>a,.nav a,summary{min-height:44px}
}
@media (max-width:850px){
  :root{--m-top:calc(56px + env(safe-area-inset-top,0px));--m-tab:60px;--m-bottom:calc(var(--m-tab) + env(safe-area-inset-bottom,0px));--m-gap:14px}
  html{scroll-behavior:auto;-webkit-text-size-adjust:100%;scroll-padding-top:calc(var(--m-top) + 12px)}
  body{-webkit-tap-highlight-color:transparent;overscroll-behavior-y:none;padding-top:var(--m-top)}
  html.m-locked,html.m-locked body{overflow:hidden}
  .sidebar,.topbar,.footer{display:none}
  #m-chrome{display:block}
  .content{padding:14px var(--m-gap) calc(var(--m-bottom) + 28px);min-height:0}
  h1{font-size:1.55rem}
  h2{font-size:1.3rem;letter-spacing:-.025em}
  .section{margin-bottom:26px;scroll-margin-top:calc(var(--m-top) + 12px)}
  .section+.section{padding-top:0}
  .section>h2,.section>.toolbar{margin-bottom:12px}
  .lead{font-size:.9rem;line-height:1.55}
  /* The app bar already names the view, so its duplicate page title is kept for screen readers only. */
  .section:not(#jobs)>h2:first-child{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
  .section:not(#jobs)>h2:first-child+.lead{margin-top:0}
  textarea{resize:none}

  /* Controls: 44px touch targets and 16px text so iOS never zooms the page on focus. */
  .button,button:not(.nav button),.toolbar>a{min-height:44px;padding:10px 14px;font-size:.9rem;border-radius:10px}
  input,textarea,select{font-size:16px;min-height:46px;padding:10px 12px;border-radius:10px}
  textarea{min-height:92px}
  input[type=checkbox],input[type=radio]{min-height:0;width:22px;height:22px;flex:none}
  label:has(>input[type=checkbox]),label:has(>input[type=radio]){display:flex;align-items:center;gap:12px;min-height:44px}
  summary{min-height:44px}
  details>summary{padding:12px 2px}
  .result-action,.bulk-result-action,#clear-results,#undo-results{min-height:44px}
  #job-visibility{min-height:46px}
  .select-result{width:24px;height:24px}

  /* App bar, tab bar, banners and toasts. */
  #m-chrome .m-top{position:fixed;top:0;left:0;right:0;z-index:20;background:color-mix(in srgb,var(--page) 90%,transparent);
    -webkit-backdrop-filter:saturate(1.4) blur(14px);backdrop-filter:saturate(1.4) blur(14px);border-bottom:1px solid var(--line)}
  #m-chrome .m-appbar{display:flex;align-items:center;gap:12px;min-height:56px;padding:env(safe-area-inset-top,0px) max(var(--m-gap),env(safe-area-inset-right)) 0 max(var(--m-gap),env(safe-area-inset-left))}
  #m-chrome .m-appbar .brand-mark{width:32px;height:32px}
  #m-chrome .m-appbar .brand-mark::before{width:18px;height:18px}
  #m-chrome .m-title{display:flex;flex-direction:column;min-width:0;flex:1;line-height:1.2}
  #m-chrome .m-title strong{font-size:1.04rem;font-weight:680;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #m-chrome .m-title small{font-size:.72rem;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #m-chrome button.m-icon{width:44px;height:44px;min-height:44px;padding:0;border:0;background:transparent;color:var(--muted);border-radius:12px}
  #m-chrome button.m-icon:active{background:var(--surface-2)}
  #m-chrome .m-svg{width:24px;height:24px;flex:none}
  #m-chrome .m-banner{padding:8px var(--m-gap);font-size:.82rem;text-align:center;background:var(--warning-bg);color:var(--warning);border-top:1px solid var(--line)}
  #m-chrome .m-banner button{display:inline;min-height:32px;padding:0 6px;border:0;background:none;color:inherit;font-weight:700;text-decoration:underline}
  #m-chrome .m-tabbar{position:fixed;left:0;right:0;bottom:0;z-index:30;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));
    padding:0 env(safe-area-inset-right,0px) env(safe-area-inset-bottom,0px) env(safe-area-inset-left,0px);background:var(--sidebar);border-top:1px solid var(--line)}
  #m-chrome .m-tab{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;min-height:var(--m-tab);
    padding:6px 2px 4px;border:0;border-radius:0;background:transparent;color:var(--muted);text-decoration:none;font-size:.68rem;font-weight:640;letter-spacing:.01em}
  #m-chrome .m-tab:active{background:var(--surface-2)}
  #m-chrome .m-tab[aria-current="page"],#m-chrome .m-tab[aria-expanded="true"]{color:var(--accent)}
  #m-chrome .m-tab[aria-current="page"]::before{content:"";position:absolute;top:0;left:30%;right:30%;height:3px;border-radius:0 0 3px 3px;background:var(--accent)}
  #m-chrome .m-badge{position:absolute;top:5px;left:calc(50% + 7px);min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--accent);
    color:var(--accent-ink);font-size:.66rem;font-weight:720;line-height:18px;text-align:center;font-variant-numeric:tabular-nums}
  #m-chrome .m-toast{position:fixed;left:var(--m-gap);right:var(--m-gap);bottom:calc(var(--m-bottom) + 12px);z-index:70;padding:13px 16px;border-radius:14px;
    background:var(--surface-3);color:var(--ink);border:1px solid var(--line-strong);box-shadow:0 12px 32px #0006;font-size:.9rem}
  #m-chrome .m-toast[data-kind="error"]{border-color:var(--negative);color:var(--negative)}

  /* "More" sheet. */
  #m-chrome .m-backdrop{position:fixed;inset:0;z-index:60;background:#0009;opacity:0;transition:opacity .2s}
  #m-chrome .m-backdrop.open{opacity:1}
  #m-chrome .m-sheet{position:fixed;left:0;right:0;bottom:0;z-index:61;max-height:min(88vh,760px);overflow-y:auto;overscroll-behavior:contain;
    background:var(--surface);border:1px solid var(--line);border-bottom:0;border-radius:22px 22px 0 0;
    padding:8px var(--m-gap) calc(18px + env(safe-area-inset-bottom,0px));transform:translateY(104%);transition:transform .26s cubic-bezier(.2,.8,.2,1)}
  #m-chrome .m-sheet.open{transform:none}
  #m-chrome .m-grabber{width:40px;height:5px;border-radius:3px;background:var(--line-strong);margin:2px auto 10px}
  #m-chrome .m-sheet-head{display:flex;align-items:center;justify-content:space-between}
  #m-chrome .m-sheet-head h2{font-size:1.2rem}
  #m-chrome button.m-close{border:0;background:transparent;color:var(--accent);font-weight:700;padding:0 6px}
  #m-chrome .m-menu{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:12px 0 14px}
  #m-chrome .m-menu a{position:relative;display:flex;align-items:center;gap:10px;min-height:58px;padding:10px 12px;border:1px solid var(--line);border-radius:14px;
    background:var(--surface-2);color:var(--ink);text-decoration:none;font-size:.9rem;font-weight:620;line-height:1.25;overflow-wrap:anywhere}
  #m-chrome .m-menu a:active{background:var(--surface-3)}
  #m-chrome .m-menu a[aria-current="page"]{border-color:var(--accent);color:var(--accent)}
  #m-chrome .m-menu .nav-icon{font-size:1.2rem;width:22px;color:var(--accent)}
  #m-chrome .m-menu .m-badge{position:static;margin-left:auto}
  #m-chrome .m-actions{display:grid;gap:8px}
  #m-chrome .m-actions button{width:100%;justify-content:center;min-height:50px;font-size:.95rem}
  #m-chrome .m-actions button[data-armed="true"]{border-color:var(--warning);color:var(--warning);background:var(--warning-bg)}
  #m-chrome .m-danger{color:var(--negative)}
  #m-chrome .m-hint,#m-chrome .m-privacy{font-size:.8rem;color:var(--muted);line-height:1.5}
  #m-chrome .m-privacy{margin-top:14px;padding-top:14px;border-top:1px solid var(--line)}

  /* Search desk. */
  .hero{margin-bottom:14px}
  .hero-heading{margin:0 0 12px;align-items:flex-start}
  .hero-heading h1{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
  .hero-heading .lead{font-size:.98rem;color:var(--ink);line-height:1.5}
  .scope{margin-top:6px;font-size:.72rem;padding:5px 9px}
  .metrics{grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-bottom:10px}
  .metric{padding:10px 8px 9px;border-radius:14px;text-align:center}
  .metric-label{justify-content:center;font-size:.64rem;line-height:1.2;letter-spacing:.01em;gap:5px}
  .metric-label::before{width:6px;height:6px}
  .metric strong{font-size:1.6rem;margin:5px 0 0}
  .metric small{display:none}
  .distribution-label{font-size:.72rem}
  .evidence-note{font-size:.74rem;line-height:1.45}
  #jobs>.toolbar{flex-direction:column;align-items:flex-start;gap:8px}
  #jobs>.toolbar>a{align-self:flex-start}
  .filters{position:sticky;top:var(--m-top);z-index:12;display:block;margin:0 calc(var(--m-gap) * -1) 6px;padding:8px var(--m-gap) 6px;
    border:0;border-bottom:1px solid var(--line);border-radius:0;background:var(--page)}
  .filters label{font-size:0;margin:0}
  .filters label.m-chipped{display:none}
  .m-searchrow{display:flex;gap:8px;align-items:stretch}
  .m-searchrow label{flex:1;min-width:0}
  .filters input[type="search"]{min-height:46px;border-radius:14px;background:var(--surface);font-weight:500}
  .filters .m-filter-toggle{display:inline-flex;align-items:center;justify-content:center;flex:none;min-width:46px;min-height:46px;padding:0 14px;border-radius:14px;font-size:.84rem;gap:6px}
  .filters .m-filter-toggle[aria-expanded="true"],.filters .m-filter-toggle[data-active="true"]{border-color:var(--accent);color:var(--accent);background:var(--accent-bg)}
  .m-chips{display:flex;gap:8px;overflow-x:auto;padding:8px 0 0;scrollbar-width:none;-webkit-overflow-scrolling:touch}
  .m-chips::-webkit-scrollbar{display:none}
  .m-filter-more{display:block}
  .m-filter-more[hidden]{display:none}
  .m-chips .m-chip{flex:none;min-height:44px;padding:0 16px;border-radius:22px;border:1px solid var(--line-strong);background:var(--surface);color:var(--muted);font-size:.86rem;font-weight:630}
  .m-chips .m-chip[aria-checked="true"]{background:var(--accent-bg);border-color:var(--accent);color:var(--accent)}
  #job-filter-result{margin:8px 2px;font-size:.84rem}
  .job-group,.alert-group{border:0;background:transparent;overflow:visible;margin:14px 0 0}
  .job-group>summary,.alert-group>summary{min-height:52px;padding:12px 14px;border:1px solid var(--line);border-radius:14px}
  .job-group[open]>summary,.alert-group[open]>summary{margin-bottom:10px}
  .job-group>p,.alert-group>p{padding:8px 4px}
  .job-row{border:1px solid var(--line);border-radius:16px;margin:0 0 10px;overflow:hidden;box-shadow:var(--shadow)}
  .job-row>summary{display:grid;grid-template-columns:minmax(0,1fr) 20px;gap:10px 8px;align-items:start;padding:14px;min-height:72px}
  .job-row>summary:has(>.result-selection){grid-template-columns:44px minmax(0,1fr) 20px;gap:10px 6px;padding-left:4px}
  .job-row>summary:active{background:var(--surface-3)}
  .job-row>summary>span:not(.row-pay){grid-column:1;min-width:0}
  .job-row>summary:has(>.result-selection)>span:not(.row-pay){grid-column:2}
  .job-row>summary>.result-selection{grid-column:1;grid-row:1/3;align-self:start;justify-content:center;width:44px;height:44px;min-height:44px;margin:-6px 0 0}
  .job-row>summary::after{grid-column:2;grid-row:1;align-self:center}
  .job-row>summary:has(>.result-selection)::after{grid-column:3}
  .job-row>summary>span:not(.row-pay) strong{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;font-size:1rem}
  .job-row>summary>.row-pay{grid-column:1/-1;grid-row:2;display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px}
  .job-row>summary:has(>.result-selection)>.row-pay{grid-column:2/-1}
  .job-row>summary>.row-pay small{margin:0}
  .job-row>summary .fit-chip{order:-1;margin:0;padding:4px 9px;font-size:.78rem;border-radius:8px}
  .job-row[open]{overflow:visible;box-shadow:none}

  /* Posting detail: a full-screen page with its own back bar, fit score first, actions next. */
  .job-row[open]>.job-evidence{position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;overflow-y:auto;overscroll-behavior:contain;
    -webkit-overflow-scrolling:touch;background:var(--page);padding:0 var(--m-gap) calc(env(safe-area-inset-bottom,0px) + 40px);border:0}
  .job-row[open]>.job-evidence>*{flex:none}
  .m-detail-bar{display:flex;order:-4;position:sticky;top:0;z-index:3;align-items:center;gap:6px;margin:0 calc(var(--m-gap) * -1);
    padding:calc(env(safe-area-inset-top,0px) + 6px) var(--m-gap) 6px 6px;background:var(--page);border-bottom:1px solid var(--line)}
  .m-detail-bar button.m-back{width:48px;min-height:48px;padding:0;border:0;background:transparent;color:var(--accent);border-radius:12px;flex:none}
  .m-detail-bar .m-svg{width:26px;height:26px}
  .m-detail-title{min-width:0;flex:1;line-height:1.25}
  .m-detail-title strong{display:block;font-size:1rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .m-detail-title small{display:block;margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .job-evidence>.fit-panel{order:-3;margin:14px 0 4px}
  .job-evidence>.toolbar{order:-2;display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:12px 0}
  .job-evidence>.toolbar>a,.job-evidence>.toolbar>button,.job-evidence>.toolbar>span{width:100%;min-height:48px;text-align:center;justify-content:center}
  .job-evidence>.toolbar>.generate-resume{grid-column:1/-1}
  .job-evidence>.toolbar>span{display:flex;align-items:center;color:var(--muted)}
  .job-evidence>.result-state,.job-evidence>.result-reconsidered,.job-evidence>.result-actions{order:-1}
  .job-evidence>.result-state{padding:14px 2px 0;font-size:.8rem;font-weight:650;color:var(--muted)}
  .job-evidence>.result-state::before{content:"Result status: ";font-weight:500}
  .job-evidence>.result-reconsidered:empty{display:none}
  .job-evidence>.result-actions{margin:4px 0 8px!important}
  .job-evidence>.muted{padding-top:12px}
  .fit-total{font-size:2.4rem}
  .evidence-grid{grid-template-columns:1fr}
  .description{max-height:55vh;-webkit-overflow-scrolling:touch}
  .resume-versions{order:0}

  /* Result management (supplied by the result-management change). Every rule is inert when its markup is absent.
     The panel is collapsed behind a toggle, the result view is a chip row, bulk actions live in a thumb-reach bar
     and the last outcome (with Undo) is a snackbar. All of them drive the original controls. */
  .m-manage-toggle.m-manage-toggle{display:flex;align-items:center;justify-content:space-between;width:100%;min-height:48px;margin:8px 0 0;padding:0 14px;border-radius:14px;
    border:1px solid var(--line);background:var(--surface);color:var(--ink);font-size:.9rem;font-weight:650}
  .m-manage-toggle::after{content:"";width:8px;height:8px;border:solid currentColor;border-width:0 2px 2px 0;transform:rotate(45deg);margin-right:4px;transition:transform .15s}
  .m-manage-toggle[aria-expanded="true"]{border-color:var(--accent);color:var(--accent);background:var(--accent-bg)}
  .m-manage-toggle[aria-expanded="true"]::after{transform:rotate(-135deg)}
  #result-controls{margin:8px 0 4px;padding:12px 14px;border-radius:14px}
  #result-controls:not(.m-open){display:none}
  #result-controls label.m-chipped,#result-controls .bulk-result-action,#result-controls #undo-results{display:none}
  #result-controls>label{margin-bottom:10px}
  #result-controls .toolbar{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
  #result-controls .toolbar label.result-selection{min-height:44px}
  #result-controls #clear-results{margin-left:auto}
  #result-controls .muted{font-size:.8rem;line-height:1.5}
  #result-action-status:empty{display:none}
  .m-chip-caption{display:block;margin:12px 2px 0;font-size:.72rem;font-weight:680;letter-spacing:.05em;text-transform:uppercase;color:var(--muted)}
  .m-filter-more .m-chips{padding-top:6px}
  #m-chrome .m-selbar{position:fixed;left:0;right:0;bottom:var(--m-bottom);z-index:29;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;
    padding:8px max(var(--m-gap),env(safe-area-inset-right)) 10px max(var(--m-gap),env(safe-area-inset-left));background:var(--sidebar);border-top:1px solid var(--line);
    box-shadow:0 -10px 24px rgba(0,0,0,.28)}
  #m-chrome .m-selbar[hidden],#m-chrome .m-snack[hidden]{display:none}
  html.m-locked #m-chrome .m-selbar{display:none}
  #m-chrome .m-selbar .m-selcount{grid-column:1/3;align-self:center;font-size:.9rem;font-weight:700;min-width:0}
  #m-chrome .m-selbar button{min-height:46px;padding:0 6px;font-size:.84rem;font-weight:650;white-space:nowrap}
  #m-chrome .m-selbar button[data-action="dismiss"]{color:var(--negative)}
  #m-chrome .m-selbar button:disabled{opacity:.45}
  #m-chrome .m-snack{position:fixed;left:var(--m-gap);right:var(--m-gap);bottom:calc(var(--m-bottom) + 12px);z-index:71;display:flex;align-items:center;gap:10px;
    padding:6px 8px 6px 16px;border-radius:14px;background:var(--surface-3);color:var(--ink);border:1px solid var(--line-strong);box-shadow:0 12px 32px rgba(0,0,0,.4)}
  html.m-selecting #m-chrome .m-snack{bottom:calc(var(--m-bottom) + 122px)}
  #m-chrome .m-snack[data-tone="error"]{border-color:var(--negative);color:var(--negative)}
  #m-chrome .m-snack span{flex:1;min-width:0;padding:6px 0;font-size:.88rem;line-height:1.4}
  #m-chrome .m-snack button{min-height:44px;padding:0 14px;border:0;background:transparent;color:var(--accent);font-weight:720}

  /* Tables become cards (labels are added by the script). */
  .table-wrap{overflow:visible;margin:8px 0}
  table.data{display:block;min-width:0;border:0}
  table.data thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
  table.data tbody{display:grid;gap:10px}
  table.data tr{display:grid;gap:7px;border:1px solid var(--line);border-radius:14px;background:var(--surface);padding:12px 14px}
  table.data td,table.data th{display:grid;grid-template-columns:minmax(84px,34%) minmax(0,1fr);gap:10px;border:0;padding:0;font-size:.86rem}
  table.data td::before,table.data tbody th::before{content:attr(data-label);color:var(--muted);font-size:.7rem;font-weight:680;letter-spacing:.06em;text-transform:uppercase;padding-top:2px}
  table.data [data-label=""]{display:block}
  table.data [data-label=""]::before{display:none}
  .stage-chips{flex-wrap:nowrap;overflow-x:auto;padding-bottom:4px;scrollbar-width:none}
  .stage-chips::-webkit-scrollbar{display:none}
  .stage-chip{flex:none}
  .kv{grid-template-columns:minmax(0,1fr);gap:2px}
  .kv strong{margin-bottom:8px}

  /* Résumé and source links: touch-sized pills in place of sentence fragments. */
  .m-links .m-sep{display:none}
  .m-links .m-sep.m-lead{display:block;height:0;overflow:hidden;visibility:hidden}
  .m-links>a{display:inline-flex;align-items:center;min-height:44px;margin:3px 8px 3px 0;padding:0 14px;border:1px solid var(--line-strong);border-radius:10px;
    background:var(--surface-2);font-size:.9rem;font-weight:620;text-decoration:none;overflow-wrap:anywhere}
  /* Watchlist, agents, résumés, profile. */
  #watchlist>ul>li{padding:14px;border-radius:16px}
  #watchlist>ul>li button,#watchlist>ul>li a.button{width:100%;margin:6px 0 0}
  #watchlist>ul>li a:not(.button){display:flex;align-items:center;justify-content:center;min-height:44px;margin:0 0 4px;border:1px solid var(--line-strong);border-radius:10px;
    background:var(--surface-2);color:var(--ink);text-decoration:none;font-weight:620;font-size:.9rem}
  .grid,.pf-map{grid-template-columns:minmax(0,1fr)}
  #agent-live-status{padding:12px 14px}
  .resume-upload input[type=file]{min-height:0}
  .lc-row input,.lc-row select{flex:1 1 100%}
  .lc-row .button{flex:1 1 100%}
  .profile-form fieldset{padding:4px 12px 12px}
  .pf-checks{gap:2px 14px}
  .pf-checks label{min-height:44px}

  /* Chat: conversation on top, composer pinned directly above the tab bar. */
  #chat{padding-bottom:calc(var(--m-composer,84px) + 8px)}
  #chat .chat-layout{grid-template-columns:1fr}
  #chat .chat-layout>div:first-child{display:flex;flex-direction:column}
  #chat .chat-layout>div:first-child>*{order:3}
  #chat-job,#chat .chat-layout>div:first-child>label[for="chat-job"]{order:1}
  #conversation{order:2;margin:10px 0}
  #review-form{order:4;margin-top:18px}
  #chat-form{position:fixed;left:0;right:0;bottom:var(--m-bottom);z-index:12;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end;
    margin:0;padding:10px max(var(--m-gap),env(safe-area-inset-right)) 10px max(var(--m-gap),env(safe-area-inset-left));border-width:1px 0 0;border-radius:0;background:var(--sidebar)}
  #chat-form label{grid-column:1/-1;font-size:0;margin:0}
  #chat-form textarea{min-height:48px;max-height:160px;height:48px;grid-column:1;border-radius:14px;padding-top:12px}
  #chat-form button{grid-column:2;margin:0;min-width:64px;min-height:48px}
  #chat-form #chat-result{grid-column:1/-1;margin:0;font-size:.8rem}
  #chat-form #chat-result:empty{display:none}
  .chat-message{padding:14px;border-radius:16px}
  .chat-side{order:6}
}
@media (max-width:850px) and (min-width:600px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  #m-chrome .m-menu{grid-template-columns:repeat(3,minmax(0,1fr))}
  #m-chrome .m-sheet{left:50%;right:auto;width:min(560px,100%);transform:translate(-50%,104%)}
  #m-chrome .m-sheet.open{transform:translate(-50%,0)}
}
@media (max-width:850px) and (prefers-reduced-motion:reduce){
  #m-chrome .m-sheet,#m-chrome .m-backdrop{transition:none}
}
@media (display-mode:standalone){
  body{-webkit-user-select:none;user-select:none}
  input,textarea,.description,.chat-message,.job-evidence,.lc-body,[contenteditable]{-webkit-user-select:text;user-select:text}
}
"""

SCRIPT = pwa.REGISTRATION_SCRIPT + r"""
(() => {
  'use strict';
  const chrome = document.getElementById('m-chrome');
  const main = document.querySelector('.main-content');
  if (!chrome || !main) return;
  const phone = matchMedia('(max-width: 850px)');
  const root = document.documentElement;
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const TAB_VIEWS = ['jobs', 'watchlist', 'pipeline', 'chat'];
  const el = (tag, attributes = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) {
      if (name === 'text') node.textContent = value; else node.setAttribute(name, value);
    }
    node.append(...children);
    return node;
  };

  // ---- Toasts -------------------------------------------------------------------------------------------
  const toastNode = $('#m-toast');
  let toastTimer = 0;
  function toast(message, kind = 'info') {
    if (!message || !phone.matches) return;
    toastNode.textContent = message;
    toastNode.dataset.kind = kind;
    toastNode.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastNode.hidden = true; }, kind === 'error' ? 7000 : 4500);
  }
  // The desktop top bar (hidden on phones) reports results next to its buttons; surface those as toasts.
  for (const id of ['run-result', 'sign-out-result']) {
    const node = document.getElementById(id);
    if (!node) continue;
    new MutationObserver(() => toast(node.textContent.trim(), node.className === 'error' ? 'error' : 'info'))
      .observe(node, {childList: true, characterData: true, subtree: true});
  }

  // ---- Banners: offline and out-of-date -----------------------------------------------------------------
  const banner = $('#m-banner');
  let hiddenAt = 0, stale = false;
  function showBanner() {
    banner.replaceChildren();
    if (navigator.onLine === false) banner.textContent = 'You are offline. Changes cannot be saved, and nothing is kept on this device.';
    else if (stale) {
      const refresh = el('button', {type: 'button', text: 'Refresh'});
      refresh.addEventListener('click', () => location.reload());
      banner.append('Results may be out of date. ', refresh);
    }
    banner.hidden = !banner.childNodes.length;
    measureTop();
  }
  addEventListener('online', showBanner);
  addEventListener('offline', showBanner);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (hiddenAt && Date.now() - hiddenAt > 10 * 60 * 1000) stale = true;
    hiddenAt = 0;
    showBanner();
  });
  const top = $('.m-top');
  function measureTop() {
    root.style.setProperty('--m-top', top.offsetHeight + 'px');
  }
  new ResizeObserver(measureTop).observe(top);

  // ---- Requests: explicit offline and sign-in-expired behaviour, no replay of writes --------------------
  const nativeFetch = window.fetch.bind(window);
  const sameOrigin = url => { try { return new URL(url, location.href).origin === location.origin; } catch { return false; } };
  const statusAllowed = () => !document.hidden && !document.getElementById('agents')?.hidden;
  let gated = null;
  // The Agents view polls every 5 s; on a phone do that only while that view is actually showing.
  function gatedStatus(input, init) {
    if (!gated) {
      gated = new Promise(resolve => {
        const ready = () => {
          if (!statusAllowed()) return;
          removeEventListener('hashchange', ready);
          document.removeEventListener('visibilitychange', ready);
          gated = null;
          resolve(nativeFetch(input, init));
        };
        addEventListener('hashchange', ready);
        document.addEventListener('visibilitychange', ready);
      });
    }
    return gated.then(response => response.clone());
  }
  window.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input.url;
    if (phone.matches && sameOrigin(url) && new URL(url, location.href).pathname === '/api/status' && !statusAllowed()) {
      return gatedStatus(input, init);
    }
    let response;
    try {
      response = await nativeFetch(input, init);
    } catch (error) {
      if (!phone.matches && !standalone) throw error;
      throw new TypeError(navigator.onLine === false
        ? 'You are offline. Nothing was saved or sent.'
        : 'Northstar cannot be reached. Check that Tailscale is connected. Nothing was saved or sent.');
    }
    if (response.status === 401 && phone.matches && sameOrigin(url) && !url.includes('/api/session')) {
      toast('Your session ended. Sign in again to continue.', 'error');
      setTimeout(() => location.replace('/'), 1500);
    }
    return response;
  };

  // ---- Navigation shell ---------------------------------------------------------------------------------
  const tabs = $$('.m-tab[data-view]');
  const moreTab = $('#m-more-tab');
  const menu = $('#m-menu');
  const title = $('#m-title');
  const subtitle = $('#m-subtitle');
  const LABELS = {'#agents': 'Schedule & agents', '#coverage': 'Source health', '#resume-lab': 'Résumés',
    '#profile': 'Profile & scoring', '#analytics': 'Analytics', '#market-ats': 'Market & ATS', '/email-preview': 'Gmail review'};
  function navLabel(link) {
    const copy = link.cloneNode(true);
    copy.querySelectorAll('.nav-icon,.nav-count').forEach(node => node.remove());
    return copy.textContent.trim();
  }
  function buildMenu() {
    const entries = [];
    const seen = new Set(TAB_VIEWS.map(view => '#' + view));
    for (const link of $$('.sidebar .nav a')) {
      const href = link.getAttribute('href');
      if (seen.has(href)) continue;
      seen.add(href);
      const section = href.startsWith('#') ? document.getElementById(href.slice(1)) : null;
      entries.push({href, icon: $('.nav-icon', link)?.textContent || '•', badge: section?.dataset.mobileBadge || '',
        label: section?.dataset.mobileLabel || LABELS[href] || navLabel(link)});
    }
    // A panel that declares data-mobile-label is reachable even if the desktop sidebar does not list it.
    for (const section of $$('.main-content > section[data-mobile-label]')) {
      const href = '#' + section.id;
      if (seen.has(href)) continue;
      seen.add(href);
      entries.push({href, icon: '▣', label: section.dataset.mobileLabel, badge: section.dataset.mobileBadge || ''});
    }
    menu.replaceChildren(...entries.map(entry => {
      const link = el('a', {href: entry.href}, el('span', {class: 'nav-icon', 'aria-hidden': 'true', text: entry.icon}), entry.label);
      if (entry.badge) link.append(el('span', {class: 'm-badge', text: entry.badge}));
      return link;
    }));
  }
  function syncChrome() {
    const section = $$('.main-content > section').find(node => !node.hidden);
    let view = section ? section.id : 'jobs';
    if (view === 'overview') view = 'jobs';
    for (const tab of tabs) {
      if (tab.dataset.view === view) tab.setAttribute('aria-current', 'page'); else tab.removeAttribute('aria-current');
    }
    if (TAB_VIEWS.includes(view)) moreTab.removeAttribute('aria-current'); else moreTab.setAttribute('aria-current', 'page');
    for (const link of $$('a', menu)) {
      if (link.getAttribute('href') === '#' + view) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current');
    }
    title.textContent = document.getElementById('view-title')?.textContent || 'Northstar';
    subtitle.textContent = $('.topbar-context small')?.textContent || '';
    const count = $('.nav a[href="#watchlist"] .nav-count')?.textContent.trim();
    const badge = $('.m-badge', tabs[1]);
    badge.textContent = count && count !== '0' ? count : '';
    badge.hidden = !badge.textContent;
  }
  buildMenu();
  syncChrome();
  addEventListener('hashchange', () => {
    closeSheet(false);
    syncChrome();
    if (location.hash === '#chat') requestAnimationFrame(() => document.getElementById('conversation')?.scrollIntoView({block: 'end'}));
  });
  addEventListener('pageshow', syncChrome);
  $('#m-refresh').addEventListener('click', () => location.reload());
  for (const tab of tabs) {
    // The tabs are buttons so the page keeps exactly one set of navigation links (the desktop sidebar).
    // Tapping the current tab returns to the top, as native tab bars do.
    tab.addEventListener('click', () => {
      if (tab.getAttribute('aria-current') === 'page') scrollTo({top: 0});
      else location.hash = '#' + tab.dataset.view;
    });
  }

  // ---- "More" sheet --------------------------------------------------------------------------------------
  const sheet = $('#m-more');
  const backdrop = $('#m-backdrop');
  const themeToggle = document.getElementById('theme-toggle');
  const themeButton = $('#m-theme');
  const runButton = $('#m-run');
  let opener = null, armedTimer = 0, installPrompt = null;
  const inertTargets = () => [$('.shell'), $('.m-top'), $('.m-tabbar')];
  function syncTheme() {
    const light = root.dataset.theme === 'light';
    themeButton.textContent = light ? 'Switch to dark mode' : 'Switch to light mode';
    $('#theme-color')?.setAttribute('content', getComputedStyle(root).getPropertyValue('--page').trim());
  }
  new MutationObserver(syncTheme).observe(root, {attributes: true, attributeFilter: ['data-theme']});
  syncTheme();
  function openSheet() {
    opener = document.activeElement;
    sheet.hidden = false; backdrop.hidden = false;
    inertTargets().forEach(node => node && (node.inert = true));
    root.classList.add('m-locked');
    moreTab.setAttribute('aria-expanded', 'true');
    void sheet.offsetHeight;
    sheet.classList.add('open'); backdrop.classList.add('open');
    $('#m-more-close').focus({preventScroll: true});
  }
  function closeSheet(restoreFocus = true) {
    if (sheet.hidden) return;
    sheet.classList.remove('open'); backdrop.classList.remove('open');
    inertTargets().forEach(node => node && (node.inert = false));
    root.classList.toggle('m-locked', Boolean(openRow));
    moreTab.setAttribute('aria-expanded', 'false');
    clearTimeout(armedTimer); runButton.removeAttribute('data-armed'); runButton.textContent = 'Run a search cycle now';
    setTimeout(() => { if (!sheet.classList.contains('open')) { sheet.hidden = true; backdrop.hidden = true; } }, 280);
    if (restoreFocus && opener?.focus) opener.focus({preventScroll: true});
  }
  moreTab.addEventListener('click', () => (sheet.hidden ? openSheet() : closeSheet()));
  $('#m-more-close').addEventListener('click', () => closeSheet());
  backdrop.addEventListener('click', () => closeSheet());
  menu.addEventListener('click', event => { if (event.target.closest('a')) closeSheet(false); });
  themeButton.addEventListener('click', () => themeToggle?.click());
  $('#m-signout').addEventListener('click', () => { closeSheet(false); document.getElementById('sign-out')?.click(); });
  // Starting a search cycle is heavy, so it needs a deliberate second tap.
  runButton.addEventListener('click', () => {
    if (runButton.dataset.armed !== 'true') {
      runButton.dataset.armed = 'true';
      runButton.textContent = 'Tap again to start the search cycle';
      armedTimer = setTimeout(() => { runButton.removeAttribute('data-armed'); runButton.textContent = 'Run a search cycle now'; }, 5000);
      return;
    }
    clearTimeout(armedTimer);
    runButton.removeAttribute('data-armed'); runButton.textContent = 'Run a search cycle now';
    closeSheet(false);
    document.getElementById('run-form')?.requestSubmit();
  });
  addEventListener('beforeinstallprompt', event => { event.preventDefault(); installPrompt = event; $('#m-install').hidden = false; });
  addEventListener('appinstalled', () => { installPrompt = null; $('#m-install').hidden = true; });
  $('#m-install').addEventListener('click', async () => {
    if (!installPrompt) return;
    installPrompt.prompt();
    await installPrompt.userChoice.catch(() => {});
    installPrompt = null; $('#m-install').hidden = true;
  });
  if (isIOS && !standalone) $('#m-ios-hint').hidden = false;
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (!sheet.hidden) closeSheet();
    else if (openRow) openRow.open = false;
  });

  // ---- Filters: chips drive the existing selects, so the existing filter logic is the single source ----
  function chipGroup(selectId, label, names, into) {
    const select = document.getElementById(selectId);
    const filters = $('.filters');
    if (!select || !filters || $(`[data-chips="${selectId}"]`, filters)) return null;
    const group = el('div', {class: 'm-chips', role: 'radiogroup', 'aria-label': label, 'data-chips': selectId});
    const chips = [...select.options].map(option => {
      const chip = el('button', {type: 'button', class: 'm-chip', role: 'radio', 'aria-checked': 'false', text: names[option.value] || option.textContent});
      chip.addEventListener('click', () => {
        select.value = option.value;
        select.dispatchEvent(new Event('input', {bubbles: true}));
        select.dispatchEvent(new Event('change', {bubbles: true}));
      });
      group.append(chip);
      return [option.value, chip];
    });
    const sync = () => chips.forEach(([value, chip]) => chip.setAttribute('aria-checked', String(select.value === value)));
    select.addEventListener('input', sync);
    select.addEventListener('change', sync);
    sync();
    select.closest('label')?.classList.add('m-chipped');
    if (into) into.append(el('span', {class: 'm-chip-caption', text: label}));
    (into || filters).append(group);
    return select;
  }
  (() => {
    const filters = $('.filters');
    const query = document.getElementById('job-query');
    if (!filters || !query) return;
    const queryLabel = query.closest('label');
    const more = el('div', {class: 'm-filter-more', id: 'm-filter-more', hidden: ''});
    const toggle = el('button', {type: 'button', class: 'm-filter-toggle', 'aria-expanded': 'false', 'aria-controls': 'm-filter-more', text: 'Filters'});
    toggle.addEventListener('click', () => {
      const open = toggle.getAttribute('aria-expanded') !== 'true';
      toggle.setAttribute('aria-expanded', String(open));
      more.hidden = !open;
    });
    const row = el('div', {class: 'm-searchrow'});
    const queryHint = query.getAttribute('placeholder');
    const syncHint = () => query.setAttribute('placeholder', phone.matches ? 'Search postings' : queryHint);
    phone.addEventListener('change', syncHint);
    syncHint();
    filters.prepend(row);
    row.append(queryLabel, toggle);
    chipGroup('job-lane', 'Review status', {'': 'All', shortlist: 'Shortlisted', needs_review: 'Needs checks', excluded: 'Screened out'});
    filters.append(more);
    const arrangement = chipGroup('job-arrangement', 'Work arrangement',
      {'': 'Any arrangement', remote: 'Remote', hybrid: 'DFW hybrid', onsite: 'DFW onsite', unknown: 'Unknown'}, more);
    // Provided by the result-management change; absent otherwise.
    const visibility = chipGroup('job-visibility', 'Result view',
      {active: 'Active', dismissed: 'Dismissed', archived: 'Archived', applied: 'Applied', cleared: 'Cleared'}, more);
    const flag = () => {
      const changed = (arrangement?.value ? 1 : 0) + (visibility && visibility.value !== 'active' ? 1 : 0);
      toggle.dataset.active = String(changed > 0);
      toggle.textContent = changed ? `Filters ·${changed}` : 'Filters';
    };
    filters.addEventListener('input', flag);
    visibility?.addEventListener('change', flag);
    flag();
  })();

  // ---- Posting detail: the existing row opens as a full-screen page with a back bar ---------------------
  let openRow = null, pushed = false, ignorePop = false, returnTo = null;
  const focusable = scope => $$('a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])', scope)
    .filter(node => node.offsetParent !== null || node === document.activeElement);
  function decorate(row) {
    const evidence = $(':scope > .job-evidence', row);
    if (!evidence) return;
    $(':scope > .m-detail-bar', evidence)?.remove();
    const summaryText = $('summary > span:not(.row-pay)', row);
    const name = $('strong', summaryText || row)?.textContent || 'Posting';
    const place = $('small', summaryText || row)?.textContent || '';
    const back = el('button', {type: 'button', class: 'm-back', 'aria-label': 'Back to results'});
    back.innerHTML = '<svg class="m-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m14.5 5-7 7 7 7"/></svg>';
    back.addEventListener('click', () => { row.open = false; });
    evidence.prepend(el('div', {class: 'm-detail-bar'}, back, el('div', {class: 'm-detail-title'}, el('strong', {text: name}), el('small', {text: place}))));
    evidence.setAttribute('role', 'dialog');
    evidence.setAttribute('aria-modal', 'true');
    evidence.setAttribute('aria-label', name);
    evidence.scrollTop = 0;
    return back;
  }
  function undecorate(row) {
    const evidence = $(':scope > .job-evidence', row);
    if (!evidence) return;
    $(':scope > .m-detail-bar', evidence)?.remove();
    for (const name of ['role', 'aria-modal', 'aria-label']) evidence.removeAttribute(name);
  }
  document.addEventListener('toggle', event => {
    const row = event.target;
    if (!(row instanceof HTMLElement) || !row.matches('.job-row')) return;
    if (row.open && phone.matches) {
      if (openRow && openRow !== row) openRow.open = false;
      openRow = row;
      returnTo = $('summary', row);
      const back = decorate(row);
      root.classList.add('m-locked');
      history.pushState({northstarDetail: true}, '');
      pushed = true;
      back?.focus({preventScroll: true});
    } else if (!row.open && row === openRow) {
      openRow = null;
      undecorate(row);
      root.classList.toggle('m-locked', !sheet.hidden);
      if (pushed) { pushed = false; ignorePop = true; history.back(); }
      returnTo?.focus({preventScroll: true});
    }
  }, true);
  addEventListener('popstate', () => {
    if (ignorePop) { ignorePop = false; return; }
    if (openRow) { pushed = false; openRow.open = false; }
  });
  addEventListener('hashchange', () => { if (openRow) { pushed = false; openRow.open = false; } });
  phone.addEventListener('change', () => {
    if (!phone.matches) { if (openRow) { pushed = false; openRow.open = false; } closeSheet(false); }
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Tab' || !openRow) return;
    const items = focusable($(':scope > .job-evidence', openRow));
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (!$(':scope > .job-evidence', openRow).contains(document.activeElement)) { event.preventDefault(); first.focus(); }
    else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });

  // ---- Result management: phone presentation of the controls supplied by the result-management change ----
  // Everything here drives the original buttons and reads their state, so the confirmation, undo and API contract
  // stay in one place. Nothing is stored: the outcome message is mirrored from the page and never persisted.
  (() => {
    const controls = document.getElementById('result-controls');
    const count = document.getElementById('result-selection-count');
    const selectAll = document.getElementById('select-all-results');
    const status = document.getElementById('result-action-status');
    const undo = document.getElementById('undo-results');
    if (!controls || !count || !selectAll || !status || !undo) return;
    const bulk = new Map($$('.bulk-result-action').map(button => [button.dataset.action, button]));

    const toggle = el('button', {type: 'button', class: 'm-manage-toggle', 'aria-expanded': 'false', 'aria-controls': 'result-controls', text: 'Manage results'});
    toggle.addEventListener('click', () => {
      const open = !controls.classList.contains('m-open');
      controls.classList.toggle('m-open', open);
      toggle.setAttribute('aria-expanded', String(open));
    });
    controls.before(toggle);

    const bar = el('div', {id: 'm-selbar', class: 'm-selbar', role: 'region', 'aria-label': 'Selected postings', hidden: ''});
    const selected = el('span', {class: 'm-selcount', 'aria-live': 'polite'});
    const clear = el('button', {type: 'button', 'aria-label': 'Clear selection', text: 'Clear'});
    const labels = {dismiss: 'Dismiss', archive: 'Archive', restore: 'Restore'};
    const proxies = [...bulk.keys()].filter(action => labels[action]).map(action => {
      const proxy = el('button', {type: 'button', 'data-action': action, text: labels[action]});
      proxy.addEventListener('click', () => bulk.get(action).click());
      return proxy;
    });
    bar.append(selected, clear, ...proxies);
    clear.addEventListener('click', () => {
      selectAll.checked = false;
      selectAll.dispatchEvent(new Event('change', {bubbles: true}));
    });
    const syncSelection = () => {
      const number = Number.parseInt(count.textContent, 10) || 0;
      selected.textContent = number === 1 ? '1 selected' : `${number} selected`;
      bar.hidden = number === 0;
      root.classList.toggle('m-selecting', number > 0 && phone.matches);
      for (const proxy of proxies) proxy.disabled = bulk.get(proxy.dataset.action).disabled;
    };
    new MutationObserver(syncSelection).observe(count, {childList: true, characterData: true, subtree: true});
    for (const button of bulk.values()) new MutationObserver(syncSelection).observe(button, {attributes: true, attributeFilter: ['disabled']});
    phone.addEventListener('change', syncSelection);

    const snack = el('div', {id: 'm-snack', class: 'm-snack', role: 'status', 'aria-live': 'polite', hidden: ''});
    const message = el('span');
    const undoProxy = el('button', {type: 'button', text: 'Undo', hidden: ''});
    snack.append(message, undoProxy);
    undoProxy.addEventListener('click', () => { snack.hidden = true; undo.click(); });
    let snackTimer = 0;
    const syncUndo = () => { undoProxy.hidden = undo.hidden || status.className !== 'success'; undoProxy.disabled = undo.disabled; };
    const showOutcome = () => {
      const text = status.textContent.trim();
      clearTimeout(snackTimer);
      if (!text || !phone.matches) { snack.hidden = true; return; }
      message.textContent = text;
      snack.dataset.tone = status.className === 'error' ? 'error' : 'info';
      snack.hidden = false;
      syncUndo();
      if (status.className !== 'error' && !/^Saving/.test(text)) snackTimer = setTimeout(() => { snack.hidden = true; }, 10000);
    };
    new MutationObserver(showOutcome).observe(status, {childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['class']});
    new MutationObserver(syncUndo).observe(undo, {attributes: true, attributeFilter: ['hidden', 'disabled']});
    chrome.append(bar, snack);
    syncSelection();

    // A posting that no longer matches (for example after Dismiss) must not leave its full-screen detail open.
    // Closing it through the normal path also pops the history entry the detail pushed.
    document.addEventListener('result-filtered', () => { if (openRow && openRow.hidden) openRow.open = false; });
    // A previous outcome must not sit on top of the next posting's detail.
    document.addEventListener('toggle', event => {
      if (event.target instanceof HTMLElement && event.target.matches('.job-row') && event.target.open && !/^Saving/.test(message.textContent)) snack.hidden = true;
    }, true);
  })();

  // ---- Tables become labelled cards on phones (CSS does the layout; this supplies labels and roles) -----
  function labelTable(table) {
    if (table.dataset.labelled) return;
    table.dataset.labelled = '1';
    const names = $$('thead th', table).map(cell => cell.textContent.trim());
    table.setAttribute('role', 'table');
    $$('thead, tbody', table).forEach(group => group.setAttribute('role', 'rowgroup'));
    $$('tr', table).forEach(row => {
      row.setAttribute('role', 'row');
      [...row.children].forEach((cell, index) => {
        cell.setAttribute('role', cell.tagName === 'TH' && cell.closest('thead') ? 'columnheader' : 'cell');
        if (cell.closest('tbody')) cell.setAttribute('data-label', index === 0 ? '' : (names[index] || ''));
      });
    });
  }
  const labelTables = scope => $$('table.data', scope).forEach(labelTable);
  labelTables(document);

  // ---- Résumé and source links are sentence fragments on desktop; phones get touch-sized pills -------------
  // The " · " separators are wrapped, not removed, so desktop text and layout stay exactly as they were.
  const RESUME_LINK = 'a[href^="/resume-file"],a[href^="/resume-compare"],a[href^="/application-agent-resume"]';
  const linkOnly = holder => [...holder.childNodes].every(node =>
    node.nodeType === 3 ? /^[\s·]*$/.test(node.textContent) : node.nodeType === 1 && node.tagName === 'A');
  function pillLinks(scope) {
    $$('li > a, p > a', scope).forEach(link => {
      const holder = link.parentElement;
      if (holder.classList.contains('m-links') || !(link.matches(RESUME_LINK) || linkOnly(holder))) return;
      holder.classList.add('m-links');
      for (const item of [...holder.children].filter(child => child.tagName === 'A')) {
        const before = item.previousSibling;
        const match = before && before.nodeType === 3 ? /\s*·\s*$/.exec(before.textContent) : null;
        if (!match) continue;
        const separator = el('span', {class: 'm-sep'});
        separator.textContent = match[0];
        if (item === holder.querySelector(':scope > a') && before.textContent.slice(0, match.index).trim()) separator.classList.add('m-lead');
        before.textContent = before.textContent.slice(0, match.index);
        before.after(separator);
      }
    });
  }
  pillLinks(main);
  new MutationObserver(records => {
    for (const record of records) for (const node of record.addedNodes) {
      if (node.nodeType !== 1) continue;
      if (node.matches('table.data')) labelTable(node); else labelTables(node);
      pillLinks(node);
    }
  }).observe(main, {childList: true, subtree: true});

  // ---- Private text is never autofilled or learned, and the composer grows as you type -------------------
  document.addEventListener('focusin', event => {
    const field = event.target;
    if (field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement) {
      if (!['checkbox', 'radio', 'file', 'button', 'submit'].includes(field.type)) {
        field.setAttribute('autocomplete', 'off');
        field.setAttribute('autocorrect', 'off');
      }
    }
  });
  const composer = document.getElementById('question');
  if (composer) {
    composer.setAttribute('enterkeyhint', 'send');
    const placeholder = composer.getAttribute('placeholder');
    const syncPlaceholder = () => composer.setAttribute('placeholder', phone.matches ? 'Ask about a company, role or posting' : placeholder);
    phone.addEventListener('change', syncPlaceholder);
    syncPlaceholder();
    composer.addEventListener('input', () => {
      if (!phone.matches) return;
      composer.style.height = 'auto';
      composer.style.height = Math.min(Math.max(composer.scrollHeight, 48), 160) + 'px';
    });
    const form = document.getElementById('chat-form');
    new ResizeObserver(() => {
      if (phone.matches && form.offsetHeight) root.style.setProperty('--m-composer', form.offsetHeight + 'px');
    }).observe(form);
  }
  const send = $('#chat-form button');
  const sendLabel = send?.textContent;
  function syncSend() {
    if (!send) return;
    send.textContent = phone.matches ? 'Ask' : sendLabel;
    send.setAttribute('aria-label', 'Ask the local assistant');
  }
  phone.addEventListener('change', syncSend);
  syncSend();

  // ---- Sign-out also asks the service worker to drop anything outside its public allowlist --------------
  document.getElementById('sign-out')?.addEventListener('click', () => {
    navigator.serviceWorker?.controller?.postMessage('northstar-prune');
  });
  measureTop();
})();
"""

SIGN_IN_STYLE = r"""
.pair{margin-top:24px;padding-top:20px;border-top:1px solid #2b394b}
.pair h2{font-size:1.05rem;letter-spacing:-.01em;margin:0 0 6px}
.pair p{font-size:.88rem;margin:6px 0}
.pair code{color:#a5c8ff;background:#0c111b;padding:2px 5px;border-radius:4px;overflow-wrap:anywhere}
.pair label{display:block;font-size:.82rem;font-weight:650;color:#a4b2c3;margin:14px 0 6px}
.pair input{width:100%;min-height:50px;padding:10px 12px;font:inherit;font-size:16px;color:#f0f4f8;background:#0c111b;border:1px solid #3b4d63;border-radius:12px}
.pair input:focus-visible,.pair button:focus-visible{outline:2px solid #70e3c4;outline-offset:3px}
.pair button{width:100%;min-height:50px;margin-top:12px;border:0;border-radius:12px;background:#70e3c4;color:#082920;font:inherit;font-weight:730}
.pair button:disabled{opacity:.55}
#pair-status{min-height:1.4em;font-size:.86rem;color:#f6c777}
@media (max-width:520px){body{place-items:start center;padding:max(20px,env(safe-area-inset-top)) 16px 24px}.sign-in{padding:24px}}
"""

PAIRING_FORM = """<section class="pair" aria-labelledby="pair-title"><h2 id="pair-title">Signing in on a phone or tablet?</h2>
<p>On the mini PC, run <code>job_dashboard.py --phone-link</code>, then paste the link it prints. The link works once and expires in three minutes.</p>
<form id="pair-form" autocomplete="off"><label for="pair-link">Sign-in link</label>
<input id="pair-link" type="text" inputmode="url" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="go" placeholder="Paste the link here">
<button type="submit">Sign in</button><p id="pair-status" role="status" aria-live="polite"></p></form></section>"""

PAIRING_SCRIPT = r"""
const pairForm = document.getElementById('pair-form');
pairForm?.addEventListener('submit', async event => {
  event.preventDefault();
  const input = document.getElementById('pair-link'), status = document.getElementById('pair-status'), button = pairForm.querySelector('button');
  const text = input.value.trim();
  const token = text.includes('#') ? text.slice(text.lastIndexOf('#') + 1) : text;
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) { status.textContent = 'That does not look like a Northstar sign-in link.'; return; }
  button.disabled = true; status.textContent = 'Signing in…';
  try {
    const response = await fetch('/api/session', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token})});
    if (!response.ok) throw new Error('This link expired or was already used. Create a new one on the mini PC.');
    input.value = '';
    location.replace('/');
  } catch (error) {
    status.textContent = error.message === 'Failed to fetch' || error.message === 'Load failed'
      ? 'Northstar cannot be reached. Check that Tailscale is connected.' : error.message;
    button.disabled = false;
  }
});
"""
