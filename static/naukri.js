'use strict';
/* Naukri auto-apply tab. Separate from app.js on purpose: it only talks to /api/naukri*, /api/naukri/agent* and /api/gmail/auth-url.
   The website never runs a browser: Start / Stop / Dry run queue a command, and the JobMailer Agent on the person's PC does the work. */
let NK = null;
const nkLines = id => $(id).value.split('\n').map(s => s.trim()).filter(Boolean);
function nkFill(d){
  NK = d; const s = d.settings, p = s.profile || {};
  $('#nk-pw-state').hidden = !d.account.password_saved;
  $('#nk-forget').hidden = !d.account.password_saved;
  $('#nk-kw').value = (s.keywords || []).join('\n'); $('#nk-loc').value = (s.locations || []).join('\n');
  $('#nk-exp').value = s.experience; $('#nk-run').value = s.max_per_run; $('#nk-day').value = s.max_per_day;
  $('#nk-cctc').value = p.current_ctc_lpa || ''; $('#nk-ectc').value = p.expected_ctc_lpa || ''; $('#nk-notice').value = p.notice_period_days ?? 30;
  $('#nk-phone').value = p.phone || ''; $('#nk-refresh-resume').checked = !!s.refresh_resume_daily; $('#nk-resave-prefs').checked = !!s.resave_preferences_twice_daily;
  $('#nk-headless').checked = !!s.headless; $('#nk-dry').checked = !!s.dry_run; $('#nk-otp').checked = s.use_mail_otp !== false;
  const m = d.mail;
  $('#nk-mail-state').innerHTML = m.gmail_can_read ? '<span class="ok">● Gmail can read verification codes</span>'
    : (m.gmail_connected ? '<span class="sub">○ Gmail connected for sending only</span>' : '<span class="bad">○ Connect Gmail first in Settings</span>');
  $('#nk-readperm').hidden = !m.gmail_connected || m.gmail_can_read;
  const st = d.status || {};
  $('#nk-status').textContent = st.session === 'needs_login' ? 'Login needed — start a run and log in to Naukri in the Chrome window on your PC'
    : (st.last_run ? `last run ${st.last_run}${st.last_summary ? ' · ' + st.last_summary : ''}` : '');
}
let nkLoading=false;
async function nkLoad(){
  if(nkLoading || !auth?.currentUser) return;
  const uid=auth.currentUser.uid; nkLoading=true;
  try{ const data=await api('/api/naukri'); if(auth.currentUser?.uid===uid) nkFill(data); }
  catch(e){ /* panel stays empty if the API is unreachable */ }
  finally{ nkLoading=false; }
}
$('#nk-save').onclick = e => busy(e.currentTarget, async () => { try{
  const body = {
    keywords: nkLines('#nk-kw'), locations: nkLines('#nk-loc'),
    experience: +$('#nk-exp').value || 0, max_per_run: +$('#nk-run').value || 20, max_per_day: +$('#nk-day').value || 40,
    headless: $('#nk-headless').checked, dry_run: $('#nk-dry').checked, use_mail_otp: $('#nk-otp').checked,
    refresh_resume_daily: $('#nk-refresh-resume').checked, resave_preferences_twice_daily: $('#nk-resave-prefs').checked,
    profile: {phone: $('#nk-phone').value.trim(), current_ctc_lpa: +$('#nk-cctc').value || 0, expected_ctc_lpa: +$('#nk-ectc').value || 0,
              notice_period_days: +$('#nk-notice').value || 0, total_experience_years: +$('#nk-exp').value || 0}};
  nkFill(await api('/api/naukri', {method:'PUT', body})); toast('Naukri settings saved', 'good');
}catch(x){ toast(x.message, 'bad'); } });
$('#nk-readperm').onclick = e => busy(e.currentTarget, async () => { try{ const r = await api('/api/gmail/auth-url?read=true'); location.href = r.url; }catch(x){ toast(x.message, 'bad'); } });
$('#nk-forget').onclick = e => busy(e.currentTarget, async () => { try{
  nkFill(await api('/api/naukri',{method:'PUT',body:{password:''}})); toast('Saved password removed','good');
}catch(x){ toast(x.message,'bad'); } });

/* ---------- PC agent: pairing ---------- */
function nkAgo(sec){
  if(sec == null) return 'never';
  if(sec < 90) return sec + ' s ago';
  if(sec < 5400) return Math.round(sec/60) + ' min ago';
  if(sec < 172800) return Math.round(sec/3600) + ' h ago';
  return Math.round(sec/86400) + ' days ago';
}
function nkAgentFill(a){
  const st = $('#nk-agent-state');
  if(!a || !a.paired){ st.textContent = 'Not connected'; st.className = 'sub'; }
  else if(a.online){ st.textContent = '● Online' + (a.host ? ' — ' + a.host : '') + (a.version ? ' (agent ' + a.version + ')' : ''); st.className = 'sub ok'; }
  else { st.textContent = '○ Offline — last seen ' + nkAgo(a.last_seen_seconds) + (a.host ? ' (' + a.host + ')' : ''); st.className = 'sub bad'; }
  $('#nk-agent-pair').textContent = a && a.paired ? 'Make a new code' : 'Connect a PC';
  $('#nk-agent-revoke').hidden = !(a && a.paired);
}
$('#nk-agent-pair').onclick = e => busy(e.currentTarget, async () => { try{
  if(NK_AGENT?.paired && !confirm('A new code disconnects the PC that is connected now. Continue?')) return;
  const r = await api('/api/naukri/agent/pair', {method:'POST'});
  $('#nk-agent-code').value = r.code; $('#nk-agent-code-box').hidden = false;
  $('#nk-agent-code').focus(); $('#nk-agent-code').select();
  nkPoll();
}catch(x){ toast(x.message, 'bad'); } });
$('#nk-agent-copy').onclick = async () => {
  const box = $('#nk-agent-code'); box.select();
  try{ await navigator.clipboard.writeText(box.value); toast('Code copied', 'good'); }
  catch(e){ document.execCommand && document.execCommand('copy'); toast('Press Ctrl+C to copy the selected code'); }
};
$('#nk-agent-revoke').onclick = e => busy(e.currentTarget, async () => { try{
  if(!confirm('Disconnect this PC? A run in progress is stopped, and the agent must be connected again with a new code.')) return;
  nkAgentFill(await api('/api/naukri/agent', {method:'DELETE'}));
  $('#nk-agent-code').value = ''; $('#nk-agent-code-box').hidden = true; toast('PC disconnected', 'good'); nkPoll();
}catch(x){ toast(x.message, 'bad'); } });

/* ---------- console ---------- */
let nkConsoleRun='', nkConsoleLast=0;
function nkConsoleReset(){
  nkConsoleRun=''; nkConsoleLast=0;
  NK_CONSOLE_RUNNING=false; NK_CONSOLE_STOPPING=false;
  renderConsoleControls();
}
function nkConsoleFill(s){
  const rid=s.run_id||'';
  if(rid!==nkConsoleRun){ nkConsoleRun=rid; nkConsoleLast=0; }
  NK_CONSOLE_RUNNING=!!s.running; NK_CONSOLE_STOPPING=!!s.stopping;
  renderConsoleControls();
  const fresh=(s.logs||[]).filter(l=>l.seq>nkConsoleLast);
  if(fresh.length){ addLines(fresh,'Naukri'); nkConsoleLast=fresh[fresh.length-1].seq; }
}
$('#nk-view-console').onclick=()=>{show('console');$('#live-console-panel').scrollIntoView({block:'start'});nkPoll();};
$('#nk-open-search').onclick=()=>{
  const keywords=nkLines('#nk-kw'), locations=nkLines('#nk-loc');
  const url=new URL('https://www.naukri.com/jobs');
  if(keywords.length) url.searchParams.set('k',keywords[0]);
  if(locations.length) url.searchParams.set('l',locations[0]);
  const experience=$('#nk-exp').value;
  if(experience!=='' && Number.isFinite(Number(experience))) url.searchParams.set('experience',experience);
  window.open(url.toString(),'_blank','noopener,noreferrer');
};

/* ---------- run state ---------- */
let NK_AGENT = null, nkPollTimer = null, nkAction = false, nkPolling = false;
function nkRunFill(s){
  NK_AGENT = s.agent || null; nkAgentFill(NK_AGENT);
  $('#nk-run-state').textContent = s.running ? (s.stopping ? 'Stopping' : (s.queued ? 'Waiting for your PC' : 'Running')) : s.state;
  $('#nk-run-message').textContent = s.message;
  $('#nk-block-help').hidden = !['access_denied','challenge'].includes(s.login_error);
  $('#nk-stage').textContent = s.stage ? 'Stage: '+s.stage : '';
  const c=s.counts||{};
  $('#nk-counts').textContent = (s.stage || Object.keys(c).length) ? `Applied: ${c.applied||0} · Skipped: ${c.skipped||0} · Failed: ${c.failed||0} · Dry-run matches: ${c.dry_run||0}` : '';
  nkConsoleFill(s);
  $('#nk-start').disabled = nkAction || !s.available || s.running;
  $('#nk-preview').disabled = nkAction || !s.available || s.running;
  $('#nk-stop').disabled = nkAction || !s.running || s.stopping;
}
let nkRetryAt=0;
async function nkPoll(){
  if(!auth?.currentUser || nkPolling || nkAction) return;
  const uid = auth.currentUser.uid; nkPolling = true;
  try{
    const s = await api('/api/naukri/run');
    if(auth.currentUser?.uid === uid && !nkAction){ nkRetryAt=0; nkRunFill(s); }
  }catch(e){
    if(auth.currentUser?.uid === uid && !nkAction){
      nkRetryAt=Date.now()+(e.status===503 ? 300000 : 30000);
      $('#nk-run-state').textContent = 'Unavailable';
      $('#nk-run-message').textContent = e.message;
      $('#nk-start').disabled = $('#nk-preview').disabled = $('#nk-stop').disabled = true;
    }
  }finally{ nkPolling = false; }
}
async function nkRunAction(action, dry=false){
  if(nkAction || !auth?.currentUser) return;
  const uid=auth.currentUser.uid;
  dry = dry || $('#nk-dry').checked;
  if(action==='start' && !dry &&
     !confirm('Start submitting Naukri applications from your PC, using your SAVED preferences and limits?')) return;
  nkAction = true;
  $('#nk-start').disabled = $('#nk-preview').disabled = $('#nk-stop').disabled = true;
  try{
    const s=await api('/api/naukri/run'+(action==='stop'?'/stop':''),{method:'POST', ...(action==='start'?{body:{dry_run:dry}}:{})});
    if(auth.currentUser?.uid!==uid) return;
    nkAction=false; nkRunFill(s); toast(s.message,'good');
  }catch(e){
    if(auth.currentUser?.uid===uid) toast(e.message,'bad');
  }finally{ nkAction=false; nkPoll(); }
}
$('#nk-start').onclick = () => nkRunAction('start');
$('#nk-preview').onclick = () => nkRunAction('start',true);
$('#nk-stop').onclick = () => nkRunAction('stop');
if(auth) auth.onAuthStateChanged(u => {
  clearInterval(nkPollTimer);
  nkRetryAt=0;
  if(u){
    // Keep unified console status working, but do not compete with dashboard boot.
    nkPollTimer=setInterval(()=>{
      if(!document.hidden && ME && !$('#app').inert && Date.now()>=nkRetryAt &&
         (Date.now()>=dashboardRetryAt || NK_CONSOLE_RUNNING)) nkPoll();
    },4000);
    if(view==='naukri'){ nkLoad(); nkPoll(); }
  }
  else {
    NK=null; NK_AGENT=null; nkConsoleReset(); nkAgentFill(null);
    $('#nk-agent-code').value=''; $('#nk-agent-code-box').hidden=true;
    $('#nk-start').disabled=$('#nk-preview').disabled=$('#nk-stop').disabled=true; $('#nk-run-message').textContent='Sign in to run.';
  }
});
