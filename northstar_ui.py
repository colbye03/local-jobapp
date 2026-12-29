"""Northstar's self-contained presentation layer. No network assets or dependencies."""

DASHBOARD_STYLE = """
:root {
  color-scheme: dark;
  --page:#0c111b; --sidebar:#101722; --surface:#141e2b; --surface-2:#192534;
  --surface-3:#233243; --ink:#f0f4f8; --muted:#a4b2c3; --subtle:#8192a8;
  --line:#2b394b; --line-strong:#3b4d63; --accent:#70e3c4; --accent-ink:#082920;
  --accent-bg:#15362f; --warning:#f6c777; --warning-bg:#352a1b;
  --negative:#f1a4a7; --negative-bg:#37252d; --info:#a5c8ff; --info-bg:#1f3047;
  --shadow:0 12px 32px #0002; --radius:12px;
  background:var(--page); color:var(--ink);
  font:14px/1.55 "Segoe UI",system-ui,-apple-system,BlinkMacSystemFont,Arial,sans-serif;
  font-synthesis:none; text-rendering:optimizeLegibility;
}
:root[data-theme="light"] {
  color-scheme:light;
  --page:#f0f3f7; --sidebar:#fff; --surface:#fff; --surface-2:#f4f7fa;
  --surface-3:#e5edf3; --ink:#142334; --muted:#526578; --subtle:#64778a;
  --line:#d9e2eb; --line-strong:#bdcbd9; --accent:#087c65; --accent-ink:#fff;
  --accent-bg:#dff5ed; --warning:#815111; --warning-bg:#fff1d7;
  --negative:#a33745; --negative-bg:#fce8eb; --info:#28589c; --info-bg:#e7effd;
  --shadow:0 8px 30px #203b5410;
}
*{box-sizing:border-box} [hidden]{display:none!important}
html{scroll-behavior:smooth} body{margin:0;min-width:0}
a{color:var(--accent);text-underline-offset:3px}
button,input,textarea,select{font:inherit}
button,summary{cursor:pointer}
button:disabled{opacity:.55;cursor:wait}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
h1,h2,h3,h4,p{margin:0} h1,h2,h3,h4{line-height:1.25;overflow-wrap:anywhere}
h1{font-size:clamp(2rem,3.7vw,2.8rem);font-weight:730;letter-spacing:-.045em}
h2{font-size:clamp(1.55rem,2.3vw,2rem);font-weight:670;letter-spacing:-.035em}
h3{font-size:1.04rem;font-weight:660;letter-spacing:-.012em}
h4{font-size:.98rem;font-weight:660}
p+ p,p+ul,ul+p,h3+p,h4+p,h2+p{margin-top:10px}
ul{padding-left:1.25rem;margin:9px 0} li+li{margin-top:7px}
small,.muted,.lead{color:var(--muted)}
.lead{max-width:82ch;line-height:1.65}
.eyebrow{font-size:.72rem;font-weight:730;letter-spacing:.11em;text-transform:uppercase;color:var(--subtle)}
.shell{display:grid;grid-template-columns:244px minmax(0,1fr);min-height:100vh}
.sidebar{position:sticky;top:0;align-self:start;height:100vh;background:var(--sidebar);border-right:1px solid var(--line);
  display:flex;flex-direction:column;padding:30px 18px 22px;gap:29px;z-index:5;overflow-y:auto}
.brand{display:flex;align-items:center;gap:12px;color:var(--ink);font-size:1.5rem;font-weight:760;letter-spacing:-.055em;text-decoration:none;padding:0 9px}
.brand-mark{height:35px;width:35px;display:grid;place-items:center;background:var(--accent-bg);border:1px solid var(--accent);border-radius:10px;color:var(--accent);flex:none}
.brand-mark::before{content:"";width:20px;height:20px;background:currentColor;clip-path:polygon(50% 0,61% 39%,100% 50%,61% 61%,50% 100%,39% 61%,0 50%,39% 39%)}
.brand-text{display:flex;flex-direction:column;line-height:1.13}
.brand-text small{font-size:.68rem;letter-spacing:.09em;text-transform:uppercase;color:var(--subtle);font-weight:620;margin-top:5px}
.nav{display:flex;flex-direction:column;gap:4px}
.nav-label{padding:0 10px;margin:8px 0 5px;font-size:.68rem;font-weight:740;letter-spacing:.09em;text-transform:uppercase;color:var(--subtle)}
.nav-label:not(:first-child){margin-top:23px}
.nav a{display:flex;align-items:center;gap:11px;border:1px solid transparent;border-radius:8px;text-decoration:none;color:var(--muted);padding:10px 10px;font-weight:560;white-space:nowrap;min-height:40px}
.nav a:hover{background:var(--surface);color:var(--ink)}
.nav a[aria-current="page"]{background:var(--accent-bg);color:var(--accent);border-color:color-mix(in srgb,var(--accent) 24%,transparent)}
.nav-icon{display:inline-flex;justify-content:center;align-items:center;width:20px;color:inherit;flex:none;font-size:1.14rem;font-weight:400}
.nav-count{margin-left:auto;color:var(--muted);font-size:.76rem;font-variant-numeric:tabular-nums}
.sidebar-bottom{margin-top:auto;padding:14px 9px 2px;border-top:1px solid var(--line);font-size:.78rem;color:var(--subtle)}
.sidebar-bottom strong{display:flex;align-items:center;gap:8px;font-size:.86rem;color:var(--ink);margin-bottom:4px}
.local-dot{width:7px;height:7px;display:inline-block;background:var(--accent);border-radius:99px;flex:none}
.workspace{min-width:0}
.topbar{display:flex;justify-content:space-between;align-items:center;gap:16px;border-bottom:1px solid var(--line);
  padding:17px clamp(20px,3.2vw,44px);min-height:76px;background:var(--page);position:sticky;top:0;z-index:4}
.topbar-context{display:flex;flex-direction:column;min-width:0;gap:3px}
.topbar-context strong{font-size:.94rem;font-weight:650}
.topbar-context small{font-size:.76rem}
.header-actions,.toolbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.header-actions{justify-content:flex-end;position:relative}
.header-actions form{margin:0;display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.header-actions [aria-live]:not(:empty){font-size:.78rem;max-width:220px}
.content{max-width:1510px;margin:0 auto;padding:35px clamp(20px,3.2vw,44px) 24px;min-height:calc(100vh - 76px);display:flex;flex-direction:column}
.main-content{min-width:0;flex:1}
.hero{padding:2px 0 0;margin-bottom:32px}
.hero-heading{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;margin:5px 0 24px}
.hero-heading h1{margin:7px 0 8px}
.hero-heading .lead{font-size:.96rem}
.hero-heading .lead strong{color:var(--ink)}
.scope{display:inline-flex;gap:8px;align-items:center;color:var(--muted);font-size:.76rem;border:1px solid var(--line);border-radius:6px;padding:7px 10px;white-space:nowrap}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:13px}
.metric{border:1px solid var(--line);border-radius:var(--radius);background:var(--surface);padding:17px 18px 16px;min-width:0;position:relative;box-shadow:var(--shadow)}
.metric-label{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:.8rem;font-weight:650}
.metric-label::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--metric-color,var(--subtle));flex:none}
.metric strong{display:block;font-size:clamp(1.9rem,3vw,2.6rem);font-weight:710;line-height:1.1;letter-spacing:-.045em;font-variant-numeric:tabular-nums;margin:11px 0 5px}
.metric small{display:block;font-size:.73rem;line-height:1.4}
.metric.shortlisted{--metric-color:var(--accent)} .metric.review{--metric-color:var(--warning)}
.metric.excluded{--metric-color:var(--negative)} .metric.alerts{--metric-color:var(--info)}
.metric.shortlisted strong{color:var(--accent)}
.screening-distribution{padding:5px 1px 9px;margin:0 0 4px}
.distribution-label{display:flex;justify-content:space-between;align-items:center;gap:10px;color:var(--muted);font-size:.75rem;margin-bottom:8px}
.distribution-label strong{font-weight:630;color:var(--ink)}
.distribution-track{display:flex;gap:3px;height:5px;background:var(--line);border-radius:4px;overflow:hidden}
.distribution-segment{min-width:2px;border-radius:4px}
.distribution-segment.shortlist{background:var(--accent)}
.distribution-segment.needs_review{background:var(--warning)}
.distribution-segment.excluded{background:var(--negative)}
.evidence-note{display:flex;align-items:baseline;gap:9px;color:var(--muted);font-size:.8rem;padding:5px 1px}
.evidence-note::before{content:"ⓘ";color:var(--info);font-size:1rem;flex:none}
.section{scroll-margin-top:95px;margin:0 0 35px;min-width:0}
.section + .section{padding-top:12px}
.section>h2,.section>.toolbar{margin-bottom:16px}
.section>h2+.lead{margin:-4px 0 18px}
.toolbar{justify-content:space-between}
.toolbar h2{margin:0}
.button,button:not(.nav button),.toolbar>a{border:1px solid var(--line-strong);border-radius:7px;background:var(--surface-2);color:var(--ink);
  display:inline-flex;align-items:center;justify-content:center;gap:7px;min-height:35px;padding:8px 12px;text-decoration:none;font-size:.84rem;font-weight:620;line-height:1.25;transition:background .14s,border-color .14s}
.button:hover,button:hover,.toolbar>a:hover{border-color:var(--accent);background:var(--surface-3)}
.button.primary{background:var(--accent);color:var(--accent-ink);border-color:var(--accent);font-weight:730}
.button.primary:hover{filter:brightness(.94)}
.button.quiet{background:transparent;border-color:var(--line);color:var(--muted)}
.button.quiet:hover{color:var(--ink);background:var(--surface-2)}
.panel,.card,.agent,.resume-compare,.chat-message,.notice{border:1px solid var(--line);border-radius:var(--radius);background:var(--surface);
  padding:18px;margin:12px 0;min-width:0;overflow-wrap:anywhere}
.panel h3,.card h3,.agent h3,.resume-compare h4{margin-bottom:8px}
.notice{background:var(--info-bg);border-color:color-mix(in srgb,var(--info) 28%,var(--line));border-left:3px solid var(--info);color:var(--ink)}
.notice strong{color:var(--info)}
.grid,.evidence-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:12px;margin:12px 0}
.grid>*{margin:0}
#resume-lab .grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))}
.pill{display:inline-flex;align-items:center;gap:5px;border:1px solid var(--line);border-radius:5px;padding:4px 7px;
  font-size:.68rem;font-weight:730;letter-spacing:.04em;color:var(--muted);background:var(--surface-2)}
.pill::before{content:"";width:6px;height:6px;background:currentColor;border-radius:50%;flex:none}
.pill.succeeded,.success{color:var(--accent)} .pill.succeeded{background:var(--accent-bg);border-color:transparent}
.pill.failed,.error,.exclusion{color:var(--negative)} .pill.failed{background:var(--negative-bg);border-color:transparent}
.pill.deferred{color:var(--warning);background:var(--warning-bg);border-color:transparent}
.agent h3{margin-top:14px}
.agent p{color:var(--muted);font-size:.88rem;margin-top:5px}
#agent-live-status{padding:14px 16px;background:var(--surface);border:1px solid var(--line);border-left:3px solid var(--info);border-radius:8px;max-width:none}
.filters{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr) minmax(0,1fr);gap:12px;
  background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:12px 16px 16px;margin:0 0 10px}
.filters label{font-size:.76rem;font-weight:650;margin:0;color:var(--muted)}
.filters input,.filters select{margin-top:6px}
#job-filter-result{min-height:0;font-size:.84rem;color:var(--muted);margin:8px 2px}
#job-filter-result:empty{display:none}
details{min-width:0}
details>summary{font-weight:650;padding:11px 1px;overflow-wrap:anywhere}
details>summary:hover{color:var(--accent)}
.job-group,.alert-group{border:1px solid var(--line);border-radius:var(--radius);background:var(--surface);margin:12px 0;overflow:hidden}
.job-group>summary,.alert-group>summary{list-style:none;display:flex;align-items:center;gap:11px;padding:16px 17px;background:var(--surface-2);font-weight:670}
/* Above offscreen rows whose real height exceeds their content-visibility placeholder. */
.job-group>summary,.alert-group>summary{position:relative;z-index:1}
.job-group>summary::-webkit-details-marker,.alert-group>summary::-webkit-details-marker,.job-row>summary::-webkit-details-marker{display:none}
.job-group>summary::before,.alert-group>summary::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--subtle);flex:none}
.job-group.shortlist>summary::before{background:var(--accent)} .job-group.needs-review>summary::before{background:var(--warning)}
.job-group.excluded>summary::before{background:var(--negative)}.alert-group>summary::before{background:var(--info)}
.job-group>summary::after,.alert-group>summary::after{content:"+";margin-left:auto;color:var(--muted);font-size:1.25rem;font-weight:400;line-height:1}
.job-group[open]>summary::after,.alert-group[open]>summary::after{content:"−"}
.job-group>p,.alert-group>p{padding:16px;color:var(--muted)}
.alert-group>.card{margin:12px 16px}
.job-item{position:relative}
.job-item:has(>.job-row[hidden]){display:none}
.job-item>.result-selection{position:absolute;left:16px;top:24px;width:24px;height:24px;justify-content:center;z-index:1}
.job-row{border-top:1px solid var(--line);background:var(--surface)}
.job-row:not([open]){content-visibility:auto;contain-intrinsic-size:auto 76px}
.job-row>summary{list-style:none;display:grid;grid-template-columns:22px minmax(0,1fr) minmax(148px,29%) 20px;gap:16px;
  align-items:center;padding:16px 17px;color:var(--ink);font-weight:500}
.job-row>summary::before{content:""}
.job-row>summary:hover,.job-item:hover>.job-row>summary,.job-row[open]>summary{background:var(--surface-2)}
.job-row>summary::after{content:"›";justify-self:end;color:var(--subtle);font-size:1.6rem;font-weight:350;line-height:1}
.job-row[open]>summary::after{transform:rotate(90deg);color:var(--accent)}
.job-row>summary strong{display:block;font-size:.94rem;font-weight:650;line-height:1.35}
.job-row small{display:block;margin-top:4px;font-size:.79rem;line-height:1.4}
.row-pay{font-variant-numeric:tabular-nums}
.row-pay strong{font-size:.87rem!important}
.job-row[data-lane="shortlist"] .row-pay small{color:var(--accent)} .job-row[data-lane="needs_review"] .row-pay small{color:var(--warning)}
.job-row[data-lane="excluded"] .row-pay small{color:var(--negative)}
.job-evidence{padding:0 18px 18px;overflow-wrap:anywhere;border-top:1px solid var(--line)}
.job-evidence>.muted{padding-top:13px;font-size:.8rem}
.job-evidence .toolbar{justify-content:flex-start;margin:16px 0}
.job-evidence .toolbar>a{font-size:.81rem}
.evidence-grid>div{border:1px solid var(--line);background:var(--surface-2);border-radius:8px;padding:13px}
.evidence-grid strong{color:var(--info);font-size:.8rem}
.evidence-grid p{margin:6px 0;font-size:.87rem}
.evidence-grid small{font-size:.78rem}
.description{white-space:pre-wrap;max-height:420px;overflow:auto;background:var(--surface-2);border:1px solid var(--line);border-radius:8px;padding:14px;font-size:.86rem;color:var(--muted)}
input,textarea,select{width:100%;min-width:0;background:var(--page);color:var(--ink);border:1px solid var(--line-strong);border-radius:7px;padding:9px 10px}
input[type="checkbox"]{width:17px;height:17px;accent-color:var(--accent);padding:0;flex:none}
input[type="checkbox"].select-result{width:24px;height:24px;margin:0}
.result-selection{display:inline-flex;align-items:center;gap:8px;margin:0;cursor:pointer}
.result-controls{border:1px solid var(--line);border-radius:var(--radius);background:var(--surface);padding:14px 16px;margin:12px 0}
.result-controls>label{margin-top:0;margin-bottom:12px}
.result-controls .toolbar{justify-content:flex-start;margin-bottom:10px}
.result-controls select{max-width:240px;display:block;margin-top:6px}
.result-state{font-weight:650;padding-top:12px}
.result-actions{margin-top:10px!important}
input::placeholder,textarea::placeholder{color:var(--subtle)}
textarea{min-height:90px;resize:vertical}
label{display:block;font-size:.83rem;font-weight:650;margin:12px 0 6px;color:var(--muted)}
input[type="file"]{font-size:.77rem;overflow:hidden}
input[type="file"]::file-selector-button{font:inherit;background:var(--surface-3);color:var(--ink);border:0;border-radius:4px;padding:6px 8px;margin-right:8px;cursor:pointer}
.resume-upload button{margin-top:10px}
.upload-result:not(:empty){display:block;margin-top:7px;font-size:.8rem}
#watchlist>ul{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:12px;margin:0}
#watchlist>ul>li{background:var(--surface);border:1px solid var(--line);padding:18px;border-radius:var(--radius);margin:0;overflow-wrap:anywhere}
#watchlist>ul>li p{font-size:.82rem;color:var(--muted);margin:9px 0 13px}
#watchlist>ul>li a{margin-right:8px}
.chat-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,27%);align-items:start;gap:18px}
.chat-side{font-size:.86rem;margin:0;position:sticky;top:96px}
.chat-side strong{color:var(--accent)}
.chat-side p{color:var(--muted)}
.chat-message p{margin:.45em 0;white-space:pre-wrap;overflow-wrap:anywhere}
.chat-message p strong{font-size:.76rem;color:var(--accent);text-transform:uppercase;letter-spacing:.06em}
.chat-message p:nth-of-type(3){margin-top:18px}
#conversation{margin:13px 0}
#conversation>.lead{padding:24px;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius)}
#chat-form{background:var(--surface);padding:16px;border-radius:var(--radius);border:1px solid var(--line)}
#chat-form label{margin-top:0}
#chat-form button,#review-form button{margin-top:12px}
.citation{font-size:.8rem;color:var(--muted);margin:0 0 14px 10px;overflow-wrap:anywhere}
.footer{font-size:.75rem;color:var(--subtle);border-top:1px solid var(--line);padding:17px 0;margin-top:24px}
@media(max-width:1150px){
  .shell{grid-template-columns:218px minmax(0,1fr)}.sidebar{padding-inline:13px}
  .metric{padding:15px 12px}.metric-label{font-size:.77rem}.topbar{gap:8px}
}
@media(max-width:850px){
  .shell{display:block}.sidebar{position:relative;height:auto;padding:16px 16px 10px;gap:13px;border-right:0;border-bottom:1px solid var(--line);overflow:visible}
  .brand{padding:0 2px;font-size:1.35rem}.brand-mark{width:30px;height:30px}.brand-mark::before{height:17px;width:17px}
  .nav{flex-direction:row;overflow:auto;gap:5px;padding:0 0 5px;scrollbar-width:thin}
  .nav-label,.sidebar-bottom{display:none}.nav a{font-size:.79rem;flex:none;min-height:34px;padding:7px 9px}.nav-icon{width:17px}
  .topbar{position:relative;min-height:0;flex-wrap:wrap;padding:11px 16px}.header-actions{justify-content:flex-start}
  .content{padding:22px 16px;min-height:60vh}.chat-side{position:static}.section{scroll-margin-top:16px}
}
@media(max-width:620px){
  .metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.metric{padding:13px 11px}.hero{margin-bottom:23px}.hero-heading{margin-bottom:16px}.scope{white-space:normal}
  .topbar-context{width:100%}.button,button:not(.nav button),.toolbar>a{font-size:.78rem;padding:7px 9px}
  .chat-layout,.filters{grid-template-columns:1fr}.filters{gap:9px;padding:12px}
  .job-row>summary{grid-template-columns:22px minmax(0,1fr) 18px;gap:6px 10px;padding:13px}
  .row-pay{grid-column:2;grid-row:2}.job-row>summary::after{grid-column:3;grid-row:1/3}
  .job-row>summary::before{grid-column:1;grid-row:1/3}.job-item>.result-selection{left:12px;top:14px}
  .job-evidence{padding-inline:12px}.panel,.card,.agent,.resume-compare,.notice,.chat-message{padding:13px}
}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important}}
"""

RESULT_SCRIPT = """
const resultRows = [...document.querySelectorAll('.job-row')];
const rowBox = row => row.parentElement.querySelector(':scope > .result-selection > .select-result');
const resultControls = document.getElementById('result-controls');
const selectAllResults = document.getElementById('select-all-results');
const resultStatus = document.getElementById('result-action-status');
const undoResults = document.getElementById('undo-results');
let resultBusy = false, undoToken = '';
try { undoToken = sessionStorage.getItem('northstar-result-undo') || ''; } catch {}
undoResults.hidden = !undoToken;
const visibleResults = () => resultRows.filter(row => !row.hidden);
function updateResultSelection() {
  const visible = visibleResults(), selected = visible.filter(row => rowBox(row).checked);
  document.getElementById('result-selection-count').textContent = selected.length + ' selected';
  selectAllResults.checked = visible.length > 0 && selected.length === visible.length;
  selectAllResults.indeterminate = selected.length > 0 && selected.length < visible.length;
  selectAllResults.disabled = resultBusy || !visible.length;
  for (const button of document.querySelectorAll('.bulk-result-action')) {
    const target = {dismiss:'dismissed', archive:'archived', restore:'active'}[button.dataset.action];
    button.disabled = resultBusy || !selected.length || selected.some(row => row.dataset.visibility === target);
  }
  document.getElementById('clear-results').disabled = resultBusy || !visible.length
    || visible.some(row => row.dataset.visibility !== 'active');
  undoResults.disabled = resultBusy;
  for (const row of resultRows) {
    rowBox(row).disabled = resultBusy;
    for (const button of row.querySelectorAll('.result-action')) {
      const target = {dismiss:'dismissed', archive:'archived', restore:'active'}[button.dataset.action];
      button.hidden = row.dataset.visibility === target || (target === 'active' && row.dataset.visibility === 'active');
      button.disabled = resultBusy;
    }
  }
}
async function manageResults(action, chosen) {
  if (resultBusy) return;
  if (action !== 'undo' && !chosen.length) return;
  if (chosen.length > 500) {
    resultStatus.textContent = 'Select at most 500 results at a time.'; return;
  }
  const needsConfirmation = chosen.length > 1 || action === 'clear';
  if (needsConfirmation && !window.confirm(action === 'clear'
      ? 'Clear ' + chosen.length + ' visible active result(s)? Records are not deleted. You can undo or restore from Cleared results.'
      : action + ' ' + chosen.length + ' selected result(s)? Application and discovery history will be preserved. You can undo this action.')) {
    resultStatus.textContent = 'Not changed.'; return;
  }
  resultBusy = true; updateResultSelection();
  resultStatus.textContent = 'Saving result visibility...'; resultStatus.className = '';
  try {
    const payload = action === 'undo' ? {action, undo_token:undoToken} : {
      action, keys:chosen.map(row => row.dataset.resultKey), confirmed:needsConfirmation,
      reason:action === 'dismiss' ? document.getElementById('dismissal-reason').value : ''
    };
    const data = await postJSON('/api/results', payload);
    for (const state of data.results) {
      const row = resultRows.find(item => item.dataset.resultKey === state.result_key);
      if (!row) continue;
      row.dataset.visibility = state.visibility;
      row.querySelector('.result-state').textContent = state.visibility
        + (state.reason ? ' · Dismissal reason: ' + state.reason : '');
      row.querySelector('.result-reconsidered').textContent = state.reconsidered;
      rowBox(row).checked = false;
    }
    undoToken = data.undo_token || '';
    try {
      if (undoToken) sessionStorage.setItem('northstar-result-undo', undoToken);
      else sessionStorage.removeItem('northstar-result-undo');
    } catch {}
    undoResults.hidden = !undoToken;
    resultStatus.textContent = data.message; resultStatus.className = 'success';
    filterJobs();
  } catch (error) {
    resultStatus.textContent = error.message; resultStatus.className = 'error';
  } finally {
    resultBusy = false; updateResultSelection();
  }
}
for (const row of resultRows) {
  rowBox(row).addEventListener('change', updateResultSelection);
  for (const button of row.querySelectorAll('.result-action')) {
    button.addEventListener('click', () => manageResults(button.dataset.action, [row]));
  }
}
for (const button of document.querySelectorAll('.bulk-result-action')) {
  button.addEventListener('click', () => manageResults(button.dataset.action,
    visibleResults().filter(row => rowBox(row).checked)));
}
selectAllResults.addEventListener('change', () => {
  for (const row of visibleResults()) rowBox(row).checked = selectAllResults.checked;
  updateResultSelection();
});
resultView.addEventListener('change', filterJobs);
document.addEventListener('result-filtered', updateResultSelection);
document.getElementById('clear-results').addEventListener('click', () => manageResults('clear', visibleResults()));
undoResults.addEventListener('click', () => manageResults('undo', []));
resultControls.hidden = false;
filterJobs();
"""

# Navigation only changes the active view and theme. Existing forms and event
# handlers remain in the DOM, and all sections are visible without JavaScript.
NAVIGATION_SCRIPT = """
const viewNames = {
  jobs: 'Search desk', overview: 'Search desk', watchlist: 'Watchlist', pipeline: 'Application pipeline',
  chat: 'Chat & corrections', 'resume-lab': 'Résumé studio', profile: 'Candidate profile',
  'application-agent': 'Application review',
  analytics: 'Career analytics',
  'market-ats': 'Market & ATS', agents: 'Agent operations', coverage: 'Search coverage'
};
const workspaceSections = [...document.querySelectorAll('.main-content > section')];
const workspaceNav = [...document.querySelectorAll('.nav a[href^="#"]')];
const viewTitle = document.getElementById('view-title');
function selectWorkspace(scroll) {
  const hash = location.hash.slice(1);
  const selected = Object.prototype.hasOwnProperty.call(viewNames, hash) ? hash : 'jobs';
  const view = selected === 'overview' ? 'jobs' : selected;
  for (const section of workspaceSections) {
    section.hidden = view === 'jobs' ? !['overview', 'jobs'].includes(section.id) : section.id !== view;
  }
  for (const link of workspaceNav) {
    if (link.getAttribute('href') === '#' + view) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  viewTitle.textContent = viewNames[view];
  document.title = 'Northstar — ' + viewNames[view];
  if (scroll) window.scrollTo({top: 0, behavior: 'instant'});
}
selectWorkspace(false);
window.addEventListener('hashchange', () => selectWorkspace(true));
const themeToggle = document.getElementById('theme-toggle');
themeToggle.hidden = false;
function setWorkspaceTheme(value) {
  const theme = value === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  themeToggle.textContent = theme === 'light' ? 'Dark mode' : 'Light mode';
  themeToggle.setAttribute('aria-pressed', String(theme === 'light'));
}
let savedWorkspaceTheme = 'dark';
try { savedWorkspaceTheme = localStorage.getItem('northstar-theme') || 'dark'; } catch {}
setWorkspaceTheme(savedWorkspaceTheme);
themeToggle.addEventListener('click', () => {
  const theme = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  setWorkspaceTheme(theme);
  try { localStorage.setItem('northstar-theme', theme); } catch {}
});
"""

SIGN_IN_STYLE = """
:root{color-scheme:dark;background:#0c111b;color:#f0f4f8;font:15px/1.6 "Segoe UI",system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px}
.sign-in{max-width:460px;width:100%;padding:35px;border:1px solid #2b394b;border-radius:16px;background:#141e2b;box-shadow:0 18px 60px #0003}
.brand-mark{width:46px;height:46px;border-radius:12px;border:1px solid #70e3c4;background:#15362f;display:grid;place-items:center;margin-bottom:24px}
.brand-mark::before{content:"";width:27px;height:27px;background:#70e3c4;clip-path:polygon(50% 0,61% 39%,100% 50%,61% 61%,50% 100%,39% 61%,0 50%,39% 39%)}
h1{font-size:2rem;letter-spacing:-.045em;line-height:1.2;margin:0 0 12px}p{color:#a4b2c3;margin:12px 0}
strong{color:#f0f4f8}.footnote{font-size:.82rem;border-top:1px solid #2b394b;padding-top:17px;margin-top:22px}
"""

# Used only for the dashboard's in-browser preview; the message / email HTML
# generation remains unchanged in report_email.py.
EMAIL_PREVIEW_STYLE = """
:root{color-scheme:dark;background:#0c111b;color:#f0f4f8;font:15px/1.65 "Segoe UI",system-ui,sans-serif}
*{box-sizing:border-box}
body{background:#141e2b;color:#f0f4f8;border:1px solid #2b394b;border-radius:14px;max-width:900px;margin:30px auto;padding:clamp(18px,4vw,42px);font:inherit}
h1,h2,h3{letter-spacing:-.025em;line-height:1.3}h1{font-size:2rem}h2{font-size:1.4rem}p,li{color:#c0cad8}strong{color:#f0f4f8}
a{color:#70e3c4;text-underline-offset:3px}hr{border:0;border-top:1px solid #2b394b;margin:26px 0}
button{background:#70e3c4;color:#082920;border:0;border-radius:7px;padding:11px 16px;cursor:pointer;font:650 14px "Segoe UI",system-ui,sans-serif}
button:disabled{opacity:.55;cursor:wait}code{color:#a5c8ff;background:#0c111b;padding:2px 4px}
:focus-visible{outline:2px solid #70e3c4;outline-offset:3px}
@media(max-width:950px){body{margin:12px}}
"""
