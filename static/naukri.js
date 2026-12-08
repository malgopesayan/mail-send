'use strict';
/* Naukri auto-apply tab. Separate from app.js on purpose: it only talks to /api/naukri and /api/gmail/auth-url. */
let NK = null;
const nkLines = id => $(id).value.split('\n').map(s => s.trim()).filter(Boolean);
function nkFill(d){
  NK = d; const s = d.settings, p = s.profile || {};
  $('#nk-user').value = d.account.username || '';
  $('#nk-pw-state').textContent = d.account.password_saved ? 'An older saved password exists (not used for website runs).' : 'Password requested only when needed.';
  $('#nk-forget').hidden = !d.account.password_saved;
  $('#nk-kw').value = (s.keywords || []).join('\n'); $('#nk-loc').value = (s.locations || []).join('\n');
  $('#nk-exp').value = s.experience; $('#nk-run').value = s.max_per_run; $('#nk-day').value = s.max_per_day;
  $('#nk-cctc').value = p.current_ctc_lpa || ''; $('#nk-ectc').value = p.expected_ctc_lpa || ''; $('#nk-notice').value = p.notice_period_days ?? 30;
  $('#nk-headless').checked = !!s.headless; $('#nk-dry').checked = !!s.dry_run; $('#nk-otp').checked = s.use_mail_otp !== false;
  const m = d.mail;
  $('#nk-mail-state').innerHTML = m.gmail_can_read ? '<span class="ok">● Gmail can read verification codes</span>'
    : (m.gmail_connected ? '<span class="sub">○ Gmail connected for sending only</span>' : '<span class="bad">○ Connect Gmail first in Settings</span>');
  $('#nk-readperm').hidden = !m.gmail_connected || m.gmail_can_read;
  const st = d.status || {};
  $('#nk-status').textContent = st.session === 'needs_login' ? 'Login needed — check credentials or complete verification locally'
    : (st.last_run ? `last run ${st.last_run}${st.last_summary ? ' · ' + st.last_summary : ''}` : '');
  $('#nk-cmd-login').textContent = `python -m naukri_bot.run --uid ${d.uid} --login      # once: visible window, then never again`;
  $('#nk-cmd-run').textContent = `python -m naukri_bot.run --uid ${d.uid}               # add --headless for no window`;
}
async function nkLoad(){ try{ nkFill(await api('/api/naukri')); }catch(e){ /* panel stays empty if the API is unreachable */ } }
$('#nk-save').onclick = e => busy(e.currentTarget, async () => { try{
  const body = {
    username: $('#nk-user').value, keywords: nkLines('#nk-kw'), locations: nkLines('#nk-loc'),
    experience: +$('#nk-exp').value || 0, max_per_run: +$('#nk-run').value || 20, max_per_day: +$('#nk-day').value || 40,
    headless: $('#nk-headless').checked, dry_run: $('#nk-dry').checked, use_mail_otp: $('#nk-otp').checked,
    profile: {current_ctc_lpa: +$('#nk-cctc').value || 0, expected_ctc_lpa: +$('#nk-ectc').value || 0,
              notice_period_days: +$('#nk-notice').value || 0, total_experience_years: +$('#nk-exp').value || 0}};
  nkFill(await api('/api/naukri', {method:'PUT', body})); toast('Naukri settings saved', 'good');
}catch(x){ toast(x.message, 'bad'); } });
$('#nk-readperm').onclick = e => busy(e.currentTarget, async () => { try{ const r = await api('/api/gmail/auth-url?read=true'); location.href = r.url; }catch(x){ toast(x.message, 'bad'); } });
$('#nk-forget').onclick = e => busy(e.currentTarget, async () => { try{
  nkFill(await api('/api/naukri',{method:'PUT',body:{password:''}})); toast('Saved password removed','good');
}catch(x){ toast(x.message,'bad'); } });
let nkPollTimer = null, nkAction = false, nkPolling = false, nkPending = null;
let nkLoginMode = null;
function nkAskPassword(dry){
  if(!auth?.currentUser || $('#nk-login-dialog').open) return;
  nkLoginMode = {dry,uid:auth.currentUser.uid};
  $('#nk-login-info').textContent = 'Log in as '+(NK?.account?.username || 'your saved Naukri account')+'.';
  $('#nk-login-password').value = '';
  $('#nk-login-dialog').showModal();
  $('#nk-login-password').focus();
}
$('#nk-login-cancel').onclick = () => $('#nk-login-dialog').close();
$('#nk-login-dialog').addEventListener('close', () => { $('#nk-login-password').value=''; nkLoginMode=null; });
$('#nk-login-form').onsubmit = e => {
  e.preventDefault();
  const mode = nkLoginMode, password = $('#nk-login-password').value;
  $('#nk-login-password').value = '';
  $('#nk-login-dialog').close();
  if(mode && mode.uid === auth?.currentUser?.uid && password) nkRunAction('start',mode.dry,password,true);
};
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
function nkRunFill(s){
  $('#nk-run-state').textContent = s.running ? (s.stopping ? 'Stopping' : 'Running') : s.state;
  $('#nk-run-message').textContent = s.message;
  $('#nk-block-help').hidden = !['access_denied','challenge'].includes(s.login_error);
  $('#nk-stage').textContent = s.stage ? 'Stage: '+s.stage : '';
  const c=s.counts||{};
  $('#nk-counts').textContent = s.stage ? `Applied: ${c.applied||0} · Skipped: ${c.skipped||0} · Failed: ${c.failed||0} · Dry-run matches: ${c.dry_run||0}` : '';
  nkConsoleFill(s);
  $('#nk-start').disabled = nkAction || !s.available || s.running;
  $('#nk-preview').disabled = nkAction || !s.available || s.running;
  $('#nk-stop').disabled = nkAction || !s.running || s.stopping;
}
async function nkPoll(){
  if(!auth?.currentUser || nkPolling || nkAction) return;
  const uid = auth.currentUser.uid; nkPolling = true;
  try{
    const s = await api('/api/naukri/run');
    if(auth.currentUser?.uid === uid && !nkAction){
      nkRunFill(s);
      if(!s.running && nkPending?.uid===uid){
        const pending=nkPending; nkPending=null;
        if(s.prompt_password) nkAskPassword(pending.dry);
      }
    }
  }catch(e){
    if(auth.currentUser?.uid === uid && !nkAction){
      $('#nk-run-state').textContent = 'Unavailable';
      $('#nk-run-message').textContent = e.message;
      $('#nk-start').disabled = $('#nk-preview').disabled = $('#nk-stop').disabled = true;
    }
  }finally{ nkPolling = false; }
}
async function nkRunAction(action, dry=false, password=null, confirmed=false){
  if(nkAction || !auth?.currentUser) return;
  const uid=auth.currentUser.uid;
  dry = dry || $('#nk-dry').checked;
  if(action==='start' && !confirmed && !dry &&
     !confirm('Start submitting Naukri applications using your SAVED preferences and limits?')) return;
  nkAction = true;
  $('#nk-start').disabled = $('#nk-preview').disabled = $('#nk-stop').disabled = true;
  try{
    const body={dry_run:dry};
    if(password!==null) body.password=password;
    const s=await api('/api/naukri/run'+(action==='stop'?'/stop':''),{method:'POST', ...(action==='start'?{body}:{})});
    if(auth.currentUser?.uid!==uid) return;
    nkPending=action==='start'?{uid,dry}:null;
    nkAction=false; nkRunFill(s); toast(s.message,'good');
  }catch(e){
    if(auth.currentUser?.uid===uid){
      if(action==='start' && e.status===428) nkAskPassword(dry);
      else toast(e.message,'bad');
    }
  }finally{ password=null; nkAction=false; nkPoll(); }
}
$('#nk-start').onclick = () => nkRunAction('start');
$('#nk-preview').onclick = () => nkRunAction('start',true);
$('#nk-stop').onclick = () => nkRunAction('stop');
if(auth) auth.onAuthStateChanged(u => {
  clearInterval(nkPollTimer);
  if(u){ nkLoad(); nkPoll(); nkPollTimer=setInterval(nkPoll,4000); }
  else { NK=null; nkPending=null; nkConsoleReset(); if($('#nk-login-dialog').open) $('#nk-login-dialog').close(); $('#nk-start').disabled=$('#nk-preview').disabled=$('#nk-stop').disabled=true; $('#nk-run-message').textContent='Sign in to run.'; }
});
