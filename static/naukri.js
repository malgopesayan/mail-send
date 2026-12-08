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
let nkConsoleRun='', nkConsoleCleared=0, nkConsoleLast=0;
function nkConsoleReset(){
  nkConsoleRun=''; nkConsoleCleared=0; nkConsoleLast=0;
  $('#nk-console').replaceChildren();
  $('#nk-console-status').textContent='Idle';
  $('#nk-console-stop').disabled=true;
}
function nkConsoleFill(s){
  const c=$('#nk-console'), rid=s.run_id||'';
  if(rid!==nkConsoleRun){ nkConsoleReset(); nkConsoleRun=rid; }
  $('#nk-console-status').textContent=s.running?(s.stopping?'Stopping':'Running'):s.state;
  $('#nk-console-stop').disabled=nkAction||!s.running||s.stopping;
  const stick=c.scrollTop+c.clientHeight>=c.scrollHeight-40;
  if(rid && !nkConsoleLast && !nkConsoleCleared) c.replaceChildren();
  for(const l of (s.logs||[])){
    if(l.seq<=Math.max(nkConsoleCleared,nkConsoleLast)) continue;
    const line=document.createElement('div'), time=document.createElement('span');
    line.className='l '+(['success','fail','warn','muted','head'].includes(l.kind)?l.kind:'muted');
    time.className='t'; time.textContent=l.t; line.append(time,document.createTextNode(l.msg));
    c.append(line); nkConsoleLast=l.seq;
  }
  while(c.childElementCount>400) c.firstElementChild.remove();
  if(stick) c.scrollTop=c.scrollHeight;
}
$('#nk-console-clear').onclick=()=>{nkConsoleCleared=nkConsoleLast;$('#nk-console').replaceChildren();};
$('#nk-console-stop').onclick=()=>nkRunAction('stop');
$('#nk-view-console').onclick=()=>{show('console');$('#nk-console-panel').scrollIntoView({block:'start'});nkPoll();};
function nkRunFill(s){
  $('#nk-run-state').textContent = s.running ? (s.stopping ? 'Stopping' : 'Running') : s.state;
  $('#nk-run-message').textContent = s.message;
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
  $('#nk-start').disabled = $('#nk-preview').disabled = $('#nk-stop').disabled = $('#nk-console-stop').disabled = true;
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
