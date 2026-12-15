"""Deterministic, text-based ATS resume PDF layout (A4, no columns or tables)."""
import copy
import io
import os
import re
from datetime import date
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable, PageBreak, KeepTogether

# Use an embedded, Times-compatible serif font where available (Render image
# installs Liberation Serif). Standard PDF fonts are the local fallback.
def _register_fonts():
    for root in ("/usr/share/fonts/truetype/liberation2", "/usr/share/fonts/truetype/liberation"):
        paths = [os.path.join(root, "LiberationSerif-" + suffix + ".ttf")
                 for suffix in ("Regular", "Bold", "Italic", "BoldItalic")]
        if all(os.path.isfile(p) for p in paths):
            names = ("ResumeSerif", "ResumeSerif-Bold", "ResumeSerif-Italic", "ResumeSerif-BoldItalic")
            for name, path in zip(names, paths):
                pdfmetrics.registerFont(TTFont(name, path))
            pdfmetrics.registerFontFamily(names[0], normal=names[0], bold=names[1],
                                          italic=names[2], boldItalic=names[3])
            return names[:3]
    return "Times-Roman", "Times-Bold", "Times-Italic"


REGULAR, BOLD, ITALIC = _register_fonts()


MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
TOKEN = rf"(?:{MONTH}\s+)?(?:19|20)\d{{2}}"
RANGE = re.compile(rf"(?<!\d)({TOKEN})\s*(?:[-–—−]|\bto\b)\s*({TOKEN}|present|current|now|ongoing)(?!\d)", re.I)
EXP_HEADING = re.compile(r"^\s*(?:professional\s+|work\s+|employment\s+|relevant\s+)?experience\s*:?\s*$|^\s*(?:employment|work history|career history)\s*:?\s*$", re.I)
END_HEADING = re.compile(r"^\s*(?:projects|personal projects|selected projects|education|technical skills|skills|certifications(?: and achievements)?|achievements|awards|publications|volunteering|languages|interests)\s*:?\s*$", re.I)


def _month_index(token, end=False, today=None):
    today = today or date.today()
    if token.lower() in {"present", "current", "now", "ongoing"}:
        return today.year * 12 + today.month - 1
    year = int(re.search(r"\d{4}", token).group())
    match = re.match(r"[A-Za-z]+", token)
    month = MONTHS.get(match.group()[:3].lower(), 1) if match else 1
    # For year-only dates use January at both ends; do not invent months.
    return year * 12 + month - 1


def experience_months(source, experience, today=None):
    """Count the union of dated employment/internship intervals, not education."""
    today = today or date.today()
    active = False
    sections = []
    for line in source.splitlines():
        if EXP_HEADING.fullmatch(line):
            active = True
            continue
        if active and END_HEADING.fullmatch(line):
            active = False
        if active:
            sections.append(line)
    dates = list(RANGE.finditer(" ".join(sections)))
    if not dates:
        # Only dates literally present in the source are eligible as fallback.
        normalized = re.sub(r"\s+", " ", source).lower()
        for item in experience:
            for match in RANGE.finditer(item.get("dates", "")):
                if re.sub(r"\s+", " ", match.group()).lower() in normalized:
                    dates.append(match)
    covered = set()
    current = today.year * 12 + today.month - 1
    for match in dates:
        a, b = match.groups()
        start, stop = _month_index(a, today=today), _month_index(b, True, today)
        if start <= stop <= current and current - start < 75 * 12:
            # Month-specific ranges include the stated final month; year-only
            # ranges are conservative because exact months are unavailable.
            inclusive = bool(re.match(r"[A-Za-z]", b))
            covered.update(range(start, stop + int(inclusive)))
    return len(covered) if dates else None


def contact_location(source):
    """Use the location on the source's contact line, if clearly identifiable."""
    for line in source.splitlines()[:8]:
        if "|" not in line or "@" not in line:
            continue
        first = line.split("|", 1)[0].strip()
        if first and not re.search(r"@|https?://|linkedin|github|\d{5}", first, re.I):
            return first[:160]
    return ""


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _txt(value):
    return escape(_clean(value))


def _skills_groups(skills):
    groups = {}
    for value in skills:
        v = value.lower()
        if re.search(r"aws|azure|cloud|docker|kubernetes|linux|ci/cd|git|deployment|pytest|jenkins|terraform", v):
            group = "Cloud, DevOps and Tools"
        elif re.search(r"pandas|numpy|data (?:analysis|clean|validation|preprocess|extraction)|excel|power bi|tableau", v):
            group = "Data Analysis"
        elif re.search(r"machine learning|deep learning|pytorch|tensorflow|scikit|llm|langchain|langgraph|rag|nlp|ocr|embedding|vector|prompt|gemini|claude|llama|qwen|ollama|openai|ai\b", v):
            group = "AI and Machine Learning"
        elif re.search(r"api|fastapi|spring|django|flask|react|angular|node|microservice|jwt|rest\b", v):
            group = "Frameworks and APIs"
        elif re.search(r"python|java|javascript|typescript|sql|database|postgres|mongo|supabase|c\+\+|c#|ruby|golang", v):
            group = "Programming and Databases"
        else:
            group = "Additional Skills"
        groups.setdefault(group, []).append(value)
    return groups


def _render(resume, cand, size, margin, two_page=False, split_at=None):
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=margin, rightMargin=margin,
                            topMargin=margin, bottomMargin=margin,
                            title=f"{cand.get('name') or 'Candidate'} - Resume",
                            author=cand.get("name") or "Candidate")
    base = ParagraphStyle("Body", fontName=REGULAR, fontSize=size,
                          leading=size * 1.15, spaceAfter=1.5, textColor=colors.black,
                          allowWidows=0, allowOrphans=0)
    name = ParagraphStyle("Name", parent=base, fontName=BOLD,
                          fontSize=23, leading=27, alignment=TA_CENTER, spaceAfter=1)
    center = ParagraphStyle("Contact", parent=base, alignment=TA_CENTER,
                            fontSize=max(9, size-.5), leading=size+1, spaceAfter=1)
    heading = ParagraphStyle("Heading", parent=base, fontName=BOLD,
                             fontSize=size+1.4, leading=size+3, spaceBefore=5,
                             spaceAfter=1, keepWithNext=True)
    role = ParagraphStyle("Role", parent=base, fontName=ITALIC,
                          spaceAfter=1, keepWithNext=True)
    label = ParagraphStyle("Label", parent=base, fontName=BOLD,
                           spaceBefore=2, spaceAfter=0, keepWithNext=True)
    bullet = ParagraphStyle("Bullet", parent=base, leftIndent=10, firstLineIndent=0,
                            bulletIndent=1, bulletFontName=REGULAR, spaceAfter=1.4)
    story = [Paragraph(_txt(cand.get("name") or "Candidate"), name)]
    if resume.get("headline"):
        story.append(Paragraph(_txt(resume["headline"]), center))
    for values in ((cand.get("location"), cand.get("phone"), cand.get("email")),
                   (cand.get("linkedin"), cand.get("github"))):
        line = " | ".join(_clean(x) for x in values if x)
        if line:
            story.append(Paragraph(_txt(line), center))
    story.append(Spacer(1, 4))

    def section(title):
        story.append(Paragraph(title, heading))
        rule = HRFlowable(width="100%", thickness=.55, color=colors.black,
                          spaceBefore=0, spaceAfter=3)
        rule.keepWithNext = True
        story.append(rule)

    def p(value, style=base, bullet_text=None):
        return Paragraph(_txt(value), style, bulletText=bullet_text)

    if resume.get("summary"):
        section("SUMMARY")
        story.append(p(resume["summary"]))
    if resume.get("skills"):
        section("TECHNICAL SKILLS")
        for group, values in _skills_groups(resume["skills"]).items():
            story.append(Paragraph(f"<b>{_txt(group)}:</b> {_txt(', '.join(values))}", base))
    if resume.get("experience"):
        section("EXPERIENCE")
        for i, item in enumerate(resume["experience"]):
            if split_at == ("experience", i):
                story.append(PageBreak())
                section("EXPERIENCE (CONTINUED)")
            rows = [p(item["company"], label)]
            sub = " | ".join(x for x in (item.get("role"), item.get("dates")) if x)
            if sub:
                rows.append(p(sub, role))
            if item.get("bullets"):
                rows.append(p(item["bullets"][0], bullet, "-"))
            else:
                rows[-1].keepWithNext = False
            story.append(KeepTogether(rows))
            story.extend(p(b, bullet, "-") for b in item.get("bullets", [])[1:])
    if split_at == ("projects", 0):
        story.append(PageBreak())
    if resume.get("projects"):
        section("PROJECTS")
        for item in resume["projects"]:
            rows = [p(item["name"], label)]
            if item.get("bullets"):
                rows.append(p(item["bullets"][0], bullet, "-"))
            else:
                rows[-1].keepWithNext = False
            story.append(KeepTogether(rows))
            story.extend(p(b, bullet, "-") for b in item.get("bullets", [])[1:])
    if split_at == ("education", 0):
        story.append(PageBreak())
    for title, key in (("EDUCATION", "education"), ("CERTIFICATIONS AND ACHIEVEMENTS", "certifications")):
        if resume.get(key):
            section(title)
            story.extend(p(x) for x in resume[key])
    doc.build(story)
    payload = out.getvalue()
    return payload, len(PdfReader(io.BytesIO(payload)).pages)


def _trim(data):
    """Remove lower-priority trailing detail first, retaining every role/degree."""
    for key in ("projects", "experience"):
        rows = data.get(key, [])
        candidates = [r for r in rows if len(r.get("bullets", [])) > 1]
        if candidates:
            max(candidates, key=lambda r: len(r["bullets"]))["bullets"].pop()
            return True
    if len(data.get("skills", [])) > 12:
        data["skills"].pop()
        return True
    if len(data.get("projects", [])) > 1:
        data["projects"].pop()
        return True
    if len(data.get("summary", "")) > 180:
        s = data["summary"]
        sentences = re.split(r"(?<=[.!?])\s+", s)
        if len(sentences) > 1:
            data["summary"] = " ".join(sentences[:-1])
            return True
    return False


def render_resume_pdf(resume, candidate, page_target):
    """Return PDF, exact rendered preview, page count and whether details were cut."""
    data = copy.deepcopy(resume)
    trimmed = False
    for _ in range(100):
        for size, margin in ((11, 36), (10.5, 34), (10, 32)):
            pdf, pages = _render(data, candidate, size, margin)
            if pages <= page_target:
                # For experienced candidates, split at a meaningful section only
                # when enough content exists; never manufacture filler.
                if page_target == 2 and pages == 1:
                    options = []
                    if len(data.get("experience", [])) >= 2:
                        options.append(("experience", len(data["experience"]) // 2))
                    if data.get("projects"):
                        options.append(("projects", 0))
                    for point in options:
                        alt, count = _render(data, candidate, 11, 36, split_at=point)
                        if count == 2:
                            reader = PdfReader(io.BytesIO(alt))
                            lengths = [len((p.extract_text() or "").strip()) for p in reader.pages]
                            if min(lengths) >= 450:
                                return alt, data, count, trimmed
                return pdf, data, pages, trimmed
        if not _trim(data):
            break
        trimmed = True
    raise ValueError("The verified resume cannot fit the page limit at a readable font size. Shorten the source or select a more concise resume.")
