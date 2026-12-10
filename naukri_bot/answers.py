"""Answers Naukri's recruiter questions: fast rules for the usual ones, the NVIDIA model for the rest."""
import difflib
import json
import re

from naukri_bot.ai import AIError, NvidiaClient, extract_json
from naukri_bot.util import logger
from naukri_bot.contact import is_phone_field, phone_value


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#. ]+", " ", (s or "").lower()).strip()


def _num(x) -> str:
    x = float(x)
    return str(int(x)) if x == int(x) else f"{x:g}"


def first_number(text: str):
    m = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(m.group()) if m else None


def match_option(answer: str | None, options: list[str]) -> int | None:
    """Index of the option that best matches `answer`, or None."""
    if answer is None or not options:
        return None
    a = _norm(answer)
    opts = [_norm(o) for o in options]
    for i, o in enumerate(opts):
        if o == a:
            return i
    for i, o in enumerate(opts):
        if a and o and (a in o or o in a) and min(len(a), len(o)) >= 2:
            return i
    close = difflib.get_close_matches(a, opts, n=1, cutoff=0.6)
    return opts.index(close[0]) if close else None


def pick_notice_option(days: int, options: list[str]) -> int | None:
    """Naukri notice-period buckets: 'Immediate', '15 Days or less', '1 Month', '2 Months', '3 Months', 'More than 3 Months'."""
    best, best_cap = None, None
    for i, o in enumerate(options):
        n = _norm(o)
        if "immediate" in n:
            cap = 0
        elif "more than" in n:
            cap = 9999
        else:
            v = first_number(n)
            if v is None:
                continue
            cap = v * 30 if "month" in n else v
        if cap >= days and (best_cap is None or cap < best_cap):
            best, best_cap = i, cap
    return best


class Answerer:
    def __init__(self, cfg: dict, ai: NvidiaClient):
        self.p = cfg["profile"]
        self.ai = ai
        self.cfg = cfg

    # --------------------------------------------------------------- profile text for prompts
    def brief(self) -> str:
        p = self.p
        lines = [
            f"Name: {p['first_name']} {p['last_name']}", f"Email: {p['email']}  Phone: {p['phone']}",
            f"Current city: {p['current_city']}; preferred locations: {', '.join(p['preferred_locations'])}",
            f"Total experience: {p['total_experience_years']} years", f"Current role: {p['current_role']} at {p['current_company']}",
            f"Skills: {', '.join(p['skills'])}", f"Years per skill: {json.dumps(p['skill_years'])}",
            f"Current CTC: {p['current_ctc_lpa']} LPA; expected CTC: {p['expected_ctc_lpa']} LPA; notice period: {p['notice_period_days']} days",
            f"Education: {p['education']}", f"Willing to relocate: {p['willing_to_relocate']}; "
            f"comfortable working from office: {p['comfortable_with_office']}; authorised to work in India: {p['work_authorization']}",
            f"Summary: {p['summary']}", f"Other facts: {p['extra_facts']}",
        ]
        return "\n".join(lines)

    # --------------------------------------------------------------- rules
    def by_rules(self, q: str, options: list[str] | None) -> str | None:
        p = self.p
        n = _norm(q)
        opts = options or []

        def yes_no(val: str) -> str | None:
            if not opts:
                return val
            i = match_option(val, opts)
            return opts[i] if i is not None else None

        lakh = "lakh" in n or "lpa" in n or "lac" in n
        if re.search(r"\bcurrent\b.*\b(ctc|salary|compensation|package)\b|\b(ctc|salary)\b.*\bcurrent\b", n):
            v = float(p["current_ctc_lpa"])
            return _num(v) if lakh else _num(v * 100000)
        if re.search(r"\bexpected\b.*\b(ctc|salary|compensation|package)\b|\b(ctc|salary)\b.*\bexpect", n):
            v = float(p["expected_ctc_lpa"])
            return _num(v) if lakh else _num(v * 100000)
        if "notice period" in n or "joining time" in n or "how soon can you join" in n or "when can you join" in n:
            days = int(p["notice_period_days"])
            if opts:
                i = pick_notice_option(days, opts)
                return opts[i] if i is not None else None
            if "month" in n:
                return _num(round(days / 30, 1))
            if "week" in n:
                return _num(round(days / 7))
            return str(days)
        if re.search(r"(total|overall)?\s*(work )?experience|years? of exp|how many years", n):
            skill = self._skill_in(n)
            if skill:
                return _num(self.p["skill_years"].get(skill, self.p["total_experience_years"]))
            if re.search(r"\bin\b|\bwith\b|\bof\b .*(python|java|react|node|sql|aws)", n) and not re.search(r"total|overall|relevant", n):
                return None            # experience in some specific tech we don't know -> let the model decide
            return _num(p["total_experience_years"])
        if "relocate" in n:
            return yes_no(p["willing_to_relocate"])
        if re.search(r"work from office|office|on.?site|wfo", n) and re.search(r"comfortable|willing|ok|okay|fine|able", n):
            return yes_no(p["comfortable_with_office"])
        if re.search(r"authori[sz]ed|eligible to work|work permit|legally", n):
            return yes_no(p["work_authorization"])
        if re.search(r"current (city|location)|where are you (based|located)|your location|current residence", n):
            if opts:
                i = match_option(p["current_city"], opts)
                return opts[i] if i is not None else None
            return p["current_city"]
        if re.search(r"preferred (job )?location|location preference", n):
            if opts:
                for loc in p["preferred_locations"]:
                    i = match_option(loc, opts)
                    if i is not None:
                        return opts[i]
                return None
            return ", ".join(p["preferred_locations"]) or p["current_city"]
        if "first name" in n:    return p["first_name"]
        if "last name" in n:     return p["last_name"]
        if re.search(r"\be-?mail\b", n):    return p["email"]
        if re.search(r"phone|mobile|contact number", n):   return p["phone"]
        if re.search(r"current (company|employer|organi[sz]ation)", n):  return p["current_company"]
        if re.search(r"current (role|designation|job title)", n):         return p["current_role"]
        if re.search(r"currently (employed|working)", n):                 return yes_no("Yes")
        return None

    def _skill_in(self, n: str) -> str | None:
        for s in sorted(self.p["skill_years"], key=len, reverse=True):
            if re.search(rf"(?<![a-z0-9]){re.escape(s.lower())}(?![a-z0-9])", n):
                return s
        return None

    # --------------------------------------------------------------- main entry
    def answer(self, question: str, options: list[str] | None = None, multi: bool = False, job_ctx: str = "") -> str | list[str] | None:
        """Text answer for free-text questions; for option questions returns the exact option text
        (or a list of them if multi). None = could not answer."""
        options = [o.strip() for o in (options or []) if o and o.strip()]
        if not options and is_phone_field({'tag': 'input', 'label': question}):
            return phone_value(self.p.get('phone'))
        if not multi:
            r = self.by_rules(question, options)
            if r is not None:
                logger.info("  Q: %s -> %s  [rule]", question[:90], r)
                return r
        if not self.ai.enabled:
            return None
        system = ("You fill a Naukri.com job-application questionnaire for the candidate below. Answer ONLY from the profile; "
                  "never invent employers, degrees, certificates or numbers that contradict it. For 'years of experience in X': "
                  "if X is in or closely related to the candidate's skills give a number not above total experience, otherwise answer 0. "
                  "For yes/no questions about willingness (relocate, shifts, office, immediate joining within notice period) lean to the "
                  "candidate's stated preferences, otherwise answer honestly. Keep free-text answers to 1-3 sentences, plain text.")
        ctx = f"CANDIDATE PROFILE:\n{self.brief()}\n"
        if job_ctx:
            ctx += f"\nJOB (for context):\n{job_ctx[:1500]}\n"
        try:
            if options:
                numbered = "\n".join(f"{i}: {o}" for i, o in enumerate(options))
                if multi:
                    user = (f"{ctx}\nQUESTION: {question}\nOPTIONS (select all that apply):\n{numbered}\n"
                            'Reply JSON: {"indexes": [<option numbers>]}')
                else:
                    user = f"{ctx}\nQUESTION: {question}\nOPTIONS:\n{numbered}\nReply JSON: {{\"index\": <option number>}}"
                data = self.ai.ask_json(user, system=system, max_tokens=300)
                if multi:
                    idx = [int(i) for i in (data.get("indexes") or []) if str(i).lstrip("-").isdigit() and 0 <= int(i) < len(options)]
                    logger.info("  Q: %s -> %s  [AI]", question[:90], [options[i] for i in idx])
                    return [options[i] for i in idx] or None
                i = int(data.get("index"))
                if 0 <= i < len(options):
                    logger.info("  Q: %s -> %s  [AI]", question[:90], options[i])
                    return options[i]
                return None
            user = f"{ctx}\nQUESTION: {question}\nReply JSON: {{\"answer\": \"<text only>\"}}"
            data = self.ai.ask_json(user, system=system, max_tokens=500)
            ans = str(data.get("answer", "")).strip()
            logger.info("  Q: %s -> %s  [AI]", question[:90], ans[:80])
            return ans or None
        except (AIError, ValueError, TypeError, AttributeError) as e:
            logger.info("  AI could not answer %r (%s)", question[:60], e)
            return None
