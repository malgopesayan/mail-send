"""Explicitly opted-in profile maintenance. Never edit preference values or apply to jobs."""
import os
import re
from urllib.parse import urlparse

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException, WebDriverException

from naukri_bot.browser import go, page_text
from naukri_bot import web_progress
from naukri_bot.util import logger

PROFILE = "https://www.naukri.com/mnjuser/profile"

def _profile_page(driver, cfg):
    go(driver, PROFILE, cfg)
    u = urlparse(driver.current_url)
    if u.hostname not in ("www.naukri.com", "naukri.com") or not u.path.startswith("/mnjuser/profile"):
        raise RuntimeError("Profile page unavailable; login or manual verification may be required")
    text = page_text(driver).lower()
    if re.search(r"access denied|verify you are human|security check|captcha|unusual activity", text):
        raise RuntimeError("Profile page requires manual security verification")

def _one(items, visible=True):
    found = [x for x in items if x.is_enabled() and (not visible or x.is_displayed())]
    return found[0] if len(found) == 1 else None

def _resume_input(driver):
    exact = driver.find_elements(By.CSS_SELECTOR, "input[type=file]#attachCV, input[type=file][name=attachCV]")
    if exact:
        return _one(exact, False)
    # Only accept a file input inside a Resume-specific section, never a photo or another upload.
    return driver.execute_script(r"""
      const heads=[...document.querySelectorAll('h2,h3,h4,.widgetTitle')].filter(e=>/^resume$/i.test(e.innerText.trim()));
      const out=new Set();
      for(const h of heads){let p=h.parentElement;
        for(let i=0;p&&i<4;i++,p=p.parentElement){
          const inputs=[...p.querySelectorAll('input[type=file]')];
          if(inputs.length===1){out.add(inputs[0]);break;}
          if(inputs.length>1)break;
        }}
      return out.size===1?[...out][0]:null;
    """)

def _upload(driver, cfg):
    path = os.path.abspath(cfg.get("profile", {}).get("resume_path") or "")
    if not os.path.isfile(path) or not path.lower().endswith((".pdf", ".doc", ".docx", ".rtf")):
        raise RuntimeError("No supported résumé saved in frontend settings")
    field = WebDriverWait(driver, 15).until(_resume_input)
    before = page_text(driver)
    field.send_keys(path)
    # Require a new visible success acknowledgement. An unchanged filename is not proof of upload.
    def success(d):
        t = page_text(d)
        return t != before and bool(re.search(r"(resume|résumé|file)\s+(?:has been\s+)?(?:uploaded|updated)\s+successfully|successfully\s+(?:uploaded|updated)\s+(?:your\s+)?(?:resume|résumé|file)", t, re.I))
    WebDriverWait(driver, 35).until(success)

def _edit_button(driver):
    return driver.execute_script(r"""
      const heads=[...document.querySelectorAll('h2,h3,h4,.widgetTitle')].filter(e=>/^(career profile|job preferences|career preferences|desired career profile)$/i.test(e.innerText.trim()));
      const out=new Set();
      for(const h of heads){let p=h.parentElement;
        for(let i=0;p&&i<4;i++,p=p.parentElement){
          const a=[...p.querySelectorAll('button,a,[role=button],span.edit,span[class*=edit],i[class*=edit]')].filter(e=>{
            const t=[e.innerText,e.getAttribute('title'),e.getAttribute('aria-label'),e.className].join(' ');
            return /\bedit\b|editIcon/i.test(t)&&e.getClientRects().length;
          });
          if(a.length===1){out.add(a[0]);break;} if(a.length>1)break;
        }}
      return out.size===1?[...out][0]:null;
    """)

def _save_button(driver):
    return driver.execute_script(r"""
      const dialogs=[...document.querySelectorAll('[role=dialog],.lightbox,.modal,.drawer')].filter(e=>e.getClientRects().length&&/career profile|job preferences|career preferences|desired career profile/i.test(e.innerText));
      const out=new Set();
      for(const d of dialogs) for(const b of d.querySelectorAll('button,input[type=submit],[role=button]')){
        if(/^(save|save changes)$/i.test((b.innerText||b.value||'').trim())&&b.getClientRects().length&&!b.disabled)out.add(b);
      }
      return out.size===1?[...out][0]:null;
    """)

def _preferences(driver):
    edit = WebDriverWait(driver, 15).until(_edit_button)
    edit.click()
    save = WebDriverWait(driver, 15).until(_save_button)
    # Intentionally do not touch any field; do not force a disabled Save.
    save.click()
    # A temporarily disabled Save is not proof of success; wait for the actual dialog to close.
    WebDriverWait(driver, 25).until(lambda d: not d.execute_script(r"""
      return [...document.querySelectorAll('[role=dialog],.lightbox,.modal,.drawer')].some(e=>
        e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&
        /career profile|job preferences|career preferences|desired career profile/i.test(e.innerText));
    """))
    if re.search(r"could not save|failed to save|please enter|something went wrong", page_text(driver), re.I):
        raise RuntimeError("Naukri did not accept the preference save")

def run(driver, cfg, tasks, preflight=False):
    results = []
    failed = False
    for name in ("resume", "preferences"):
        if name not in tasks:
            continue
        web_progress.emit("Step", step="maintenance_" + name)
        try:
            _profile_page(driver, cfg)
            if name == "resume":
                _upload(driver, cfg)
            else:
                _preferences(driver)
            web_progress.emit("Step", step="maintenance_" + name + "_done")
            results.append(name + " completed")
        except (TimeoutException, WebDriverException, RuntimeError, OSError) as exc:
            logger.info("Profile maintenance %s not confirmed (%s). No further attempts this slot.", name, type(exc).__name__)
            web_progress.emit("Step", step="maintenance_" + name + "_failed")
            results.append(name + " not confirmed; check manually")
            failed = True
            # Stop on blocked or unexpected pages rather than continuing blindly.
            break
    web_progress.emit("Summary", text="; ".join(results))
    if not preflight:
        web_progress.emit("Finished")
    return 1 if failed else 0
