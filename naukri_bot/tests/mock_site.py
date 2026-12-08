"""A tiny fake Naukri used to exercise the bot end-to-end without touching the real site."""
from flask import Flask, make_response, request

app = Flask(__name__)
STATE = {"applied": [], "answers": [], "company_url": ""}

JOBS = {
    "111111111111": dict(t="Python Developer", c="Acme AI", exp="1-3 Yrs", loc="Pune", kind="direct"),
    "222222222222": dict(t="AI Engineer", c="Bot Labs", exp="0-2 Yrs", loc="Pune", kind="chat"),
    "333333333333": dict(t="Senior Python Developer", c="BigCorp", exp="6-9 Yrs", loc="Pune", kind="direct"),
    "444444444444": dict(t="Backend Engineer", c="ExtSite Ltd", exp="1-2 Yrs", loc="Pune", kind="external"),
    "555555555555": dict(t="GenAI Developer", c="Redesign Inc", exp="1-3 Yrs", loc="Pune", kind="renamed"),
}

CARD = """<div class="srp-jobtuple-wrapper"><div class="cust-job-tuple"><a class="title" href="/job-listings-{slug}-{id}" title="{t}">{t}</a>
<a class="comp-name">{c}</a><span class="expwdth">{exp}</span><span class="locWdth">{loc}</span></div></div>"""

@app.route("/")
def home():
    logged = request.cookies.get("nauk_at")
    return f"<html><body>{'<div class=nI-gNb-drawer__icon>me</div>' if logged else '<a id=login_Layer href=/nlogin/login>Login</a>'}</body></html>"

@app.route("/<kw>-jobs-in-<loc>")
@app.route("/<kw>-jobs")
def search(kw="x", loc=""):
    cards = "".join(CARD.format(slug=j["t"].lower().replace(" ", "-"), id=i, **{k: v for k, v in j.items() if k != "kind"}) for i, j in JOBS.items())
    return f"<html><body><div id=listContainer>{cards}</div></body></html>"

JOB_PAGE = """<html><body><h1 class="styles_jd-header-title__x1">{t}</h1>
<div class="styles_jd-header-comp-name__y"><a>{c}</a></div>
<section class="styles_job-desc-container__z"><div class="styles_JDC__dang-inner-html__q">We need Python, FastAPI and LLM skills. Great team.</div></section>
{buttons}
<div id="out"></div>
<script>
const KIND="{kind}";
const Q=[
 {{q:"What is your notice period?", type:"opts", opts:["Immediate","15 Days or less","1 Month","2 Months","3 Months","More than 3 Months"]}},
 {{q:"What is your expected CTC in lakhs?", type:"text"}},
 {{q:"How many years of experience do you have in Kubernetes?", type:"text"}},
 {{q:"Are you comfortable working from office?", type:"opts", opts:["Yes","No"]}}
];
let step=0;
function done(){{document.getElementById('out').innerHTML='<div class="apply-message">You have successfully applied to this job</div>';
 fetch('/applied/{id}',{{method:'POST'}});}}
function ask(){{
  const d=document.getElementById('drawer'); if(step>=Q.length){{d.remove(); return done();}}
  const q=Q[step]; const m=document.createElement('div'); m.className='botMsg'; m.textContent=q.q; d.querySelector('.msgs').appendChild(m);
  const inp=d.querySelector('.inp'); inp.innerHTML='';
  if(q.type==='opts'){{ q.opts.forEach(o=>{{const l=document.createElement('label'); l.className='ssrc__label'; l.textContent=o; l.onclick=()=>{{window.sel=o; document.querySelectorAll('.ssrc__label').forEach(x=>x.style.fontWeight=x===l?'bold':'normal');}}; inp.appendChild(l);}});
     const s=document.createElement('div'); s.className='sendMsg'; s.textContent='Save'; s.onclick=()=>{{if(!window.sel)return; log(window.sel); window.sel=null; step++; setTimeout(ask,300);}}; inp.appendChild(s);}}
  else {{ const t=document.createElement('div'); t.className='textArea'; t.contentEditable='true'; inp.appendChild(t);
     const s=document.createElement('div'); s.className='sendMsg'; s.textContent='Save'; s.onclick=()=>{{if(!t.textContent.trim())return; log(t.textContent); step++; setTimeout(ask,300);}}; inp.appendChild(s);}}
}}
function log(a){{fetch('/answer',{{method:'POST',body:Q[step].q+' => '+a}});}}
function startChat(){{ const d=document.createElement('div'); d.id='drawer'; d.className='chatbot_DrawerContentWrapper'; d.style.cssText='position:fixed;right:0;top:0;width:360px;height:100%;background:#fff;border:1px solid #888';
  d.innerHTML='<div class="msgs"></div><div class="inp"></div>'; document.body.appendChild(d); ask(); }}
function applyClick(){{ if(KIND==='chat') startChat(); else done(); }}
</script></body></html>"""

@app.route("/job-listings-<slug>-<jid>")
def job(slug, jid):
    j = JOBS[jid]
    kind = j["kind"]
    if kind == "external":
        buttons = f'<button id="company-site-button" onclick="window.open(\'{STATE["company_url"]}\')">Apply on company site</button>'
    elif kind == "renamed":      # layout change: id/class the bot has never seen
        buttons = '<button data-action="apply-now" class="x9f3-cta" onclick="applyClick()">Apply</button>'
    else:
        buttons = '<button id="apply-button" class="styles_apply-button__a" onclick="applyClick()">Apply</button>'
    return JOB_PAGE.format(t=j["t"], c=j["c"], id=jid, buttons=buttons, kind="chat" if kind == "chat" else "direct")

@app.route("/applied/<jid>", methods=["POST"])
def applied(jid):
    STATE["applied"].append(jid); return "ok"

@app.route("/answer", methods=["POST"])
def answer():
    STATE["answers"].append(request.get_data(as_text=True)); return "ok"

@app.route("/state")
def state():
    return STATE

@app.route("/nlogin/login")
def login():
    return ("<html><body><form method=post action=/nlogin/do>"
            "<input id=usernameField name=username type=text placeholder='Enter Email ID / Username'>"
            "<input id=passwordField name=password type=password placeholder='Enter Password'>"
            "<button type=submit class=loginButton>Login</button></form></body></html>")


@app.route("/nlogin/do", methods=["POST"])
def login_do():
    if request.form.get("username") != "me@x.com" or request.form.get("password") != "secret":
        return "<html><body><p>Invalid details. Please check the Email ID - Password combination.</p></body></html>"
    STATE["login_ok"] = STATE.get("login_ok", 0) + 1
    if STATE.get("otp_required"):
        return ("<html><body><h3>Verify your account</h3><p>We have sent an OTP to your e-mail.</p>"
                "<form method=post action=/nlogin/otp><input name=otp maxlength=6 placeholder='Enter OTP'>"
                "<button type=submit>Verify</button></form></body></html>")
    r = make_response('<html><body><meta http-equiv="refresh" content="0;url=/"></body></html>')
    r.set_cookie("nauk_at", "tok")          # session cookie on purpose (no expiry): Chrome would drop it on close
    return r


@app.route("/nlogin/otp", methods=["POST"])
def login_otp():
    if request.form.get("otp") != STATE.get("otp"):
        return "<html><body><p>Invalid OTP</p></body></html>"
    r = make_response('<html><body><meta http-equiv="refresh" content="0;url=/"></body></html>')
    r.set_cookie("nauk_at", "tok")
    return r
