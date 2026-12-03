"""Internships (with or without a PPO) — big tech to funded startups — in India, and remote ones open globally.

2026-12-03, Tejmul (approved "all", target 500): "scrape for internship to ppo, or just internship
opportunities in all big tech companies to startups with series A fund raise, for all roles related to ai,
sde, fde, gen ai … from india as a category, and remote all international countries intern for global".

TWO CATEGORIES
    India            the internship is located in India — on-site, hybrid, or remote within India
    Remote — global  a remote internship someone in India may take: worldwide, India named, or APAC
                     (normalize.remote_from_india via global_remote_hunt.eligible). "Remote — US" is dropped:
                     it needs local work authorisation; an on-site internship abroad is dropped too.

SOURCES (all public; nothing logged in)
    amazon       amazon.jobs/en/search.json — Amazon's own public search API
    google       google.com/about/careers — the job list Google embeds in its own results page
    big-tech ATS Greenhouse / Lever / Ashby boards of well-known companies (Stripe, Databricks, Coinbase, …)
    boards       every startup board the Agent Reach + keyless search found (cached) + intern searches
    linkedin     `agent-reach linkedin jobs "<role> intern <place>" --backend public-web` — the company's own
                 board is then looked for; a listing it cannot confirm is kept, labelled unconfirmed
    himalayas    country=India (worldwide + lists that include India), intern queries
    wwr          We Work Remotely RSS, intern titles, region "Anywhere in the World"
    freehire     the existing junior/intern scraper (scrapers/freehire.py)
    internshala  public listing pages only (robots.txt allows /internships/<category>/ paths; it disallows
                 query strings and /internship/details/, which are never requested)
    NOT read: Workday career sites (NVIDIA, Adobe, Salesforce, Intel, …) answer automated requests with 429 —
    they are not worked around; their internships appear only through LinkedIn's public listings.

FUNDING (startups) — proved, never guessed: YC's own stage ("Growth" = past Series A), the funding-news feeds
(scrapers/funding_rss.py), and an Agent Reach / keyless search per startup for "<name> Series A". A startup with
no proof is kept as "funding unknown"; one proved seed-only says so.

PPO — "yes (posting says …)" when the description names PPO / pre-placement offer / return offer / conversion
to full-time; else "not mentioned".

    uv run python scripts/intern_hunt.py --target 500
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import html as htmlmod
import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import global_remote_hunt as g  # noqa: E402
import remote_intl_hunt as h  # noqa: E402
from jobhunter import admission  # noqa: E402
from jobhunter import normalize as norm  # noqa: E402
from jobhunter import remote_boards as rb  # noqa: E402
from jobhunter.india_boards import board_name  # noqa: E402
from jobhunter.research import reach, web  # noqa: E402
from jobhunter.scrapers.base import html_to_text  # noqa: E402

log = logging.getLogger("intern_hunt")
UA = {"User-Agent": "Mozilla/5.0 (compatible; jobhunter/1.0; +public job boards)"}
OUT_DIR = ROOT / "data" / "remote_intl"
g.MODE = "india"

# ---------------------------------------------------------------- what an internship we want looks like

INTERN = re.compile(r"(?i)\b(intern|interns|internship|internships|co-?op|trainee|working student|"
                    r"summer (?:student|engineer|analyst))\b")
TECH = re.compile(r"(?i)software|\bsde\b|\bswe\b|engineer|developer|machine learning|\bml\b|\bai\b|"
                  r"artificial intelligence|gen ?ai|generative|\bllm|\bnlp\b|computer vision|data scien|"
                  r"deep learning|back[- ]?end|front[- ]?end|full[- ]?stack|devops|\bsre\b|cloud|platform|"
                  r"infrastructure|mobile|android|\bios\b|web dev|applied (?:ai|scien)|agent|forward deployed|"
                  r"\bfde\b|product engineer|programming|python|react|node|golang|research scien")
NOT_TECH = re.compile(r"(?i)\b(sales|marketing|hr|human resources|recruit\w*|talent|finance|financial|accounting|"
                      r"legal|graphic|content|writer|writing|business|operations|ops|supply chain|logistics|"
                      r"customer|support|social media|seo|teaching|tutor|admin\w*|warehouse|whs|mechanical|"
                      r"electrical|civil|chemical|hardware|vlsi|asic|rtl|analog|silicon|chip|physical design|"
                      r"manufacturing|economics|policy|mba|analyst|ux|ui/ux|designer|video|editor|photograph\w*|"
                      r"community|partnership|procurement|audit|tax|treasury|program manager|project manager|"
                      r"product manager|product management|fpga|embedded|firmware|robotics|semiconductor|"
                      r"packaging|thermal|rf|antenna|optical|biology|chemistry|clinical|compliance|testing|tester|"
                      r"qa|quality)\b")
INDIA = re.compile(r"(?i)\bindia\b|bengaluru|bangalore|hyderabad|\bpune\b|gurugram|gurgaon|noida|delhi|mumbai|"
                   r"chennai|kolkata|ahmedabad|jaipur|kochi|trivandrum|thiruvananthapuram|indore|chandigarh|"
                   r"coimbatore|mysore|mysuru|bhubaneswar|nagpur|lucknow|vadodara|surat|\bgoa\b|work from home")
REMOTE = re.compile(r"(?i)remote|work from home|wfh|anywhere|worldwide|distributed")
PPO = re.compile(r"(?i)\bppo\b|pre[- ]placement offer|return offer|(?:full[- ]time|permanent) (?:offer|conversion|"
                 r"role|position|opportunit)|convert(?:ed|ible|s)? (?:to|into) (?:a )?(?:full[- ]time|permanent)|"
                 r"conversion (?:to|into|opportunit)|potential (?:for|of) (?:a )?full[- ]time")
GRAD = re.compile(r"(?i)(?:class of|batch of|graduating in|graduation (?:year|date)[^.]{0,20}?|grad(?:uate)?s? of|"
                  r"passing out in|pass(?:ing)?[- ]?out)\s*[:\-]?\s*(20(?:2[5-9]|3[0-1]))|\b(20(?:2[5-9]))\s*"
                  r"(?:batch|grads?|graduates?|passouts?|pass-outs?)\b")
DURATION = re.compile(r"(?i)\b(\d{1,2})\s*(?:-|to|–)?\s*(\d{1,2})?\s*(months?|weeks?)\b")
# NGOs, placement / staffing firms, and job aggregators that repost other companies' internships
AGENCY = re.compile(r"(?i)foundation|\bngo\b|\btrust\b|society|charit|quickhyre|hiring partner|placement|consultan|"
                    r"staffing|recruitment|manpower|^remote company$|internshiphub")
SENIOR_INTERN = re.compile(r"(?i)\bphd\b|ph\.d|doctoral|postdoc")     # kept, but labelled in role group

BIGTECH_BOARDS = [("greenhouse", s) for s in (
    "stripe", "databricks", "airbnb", "coinbase", "cloudflare", "pinterest", "anthropic", "figma", "dropbox",
    "rubrik", "postman", "phonepe", "razorpaysoftwareprivatelimited", "sprinklr", "inmobi", "glean", "samsara",
    "twilio", "gitlab", "mongodb", "elastic", "datadog", "robinhood", "lyft", "reddit", "duolingo", "asana",
    "zscaler", "okta", "nutanix", "purestorage", "hubspot", "intercom", "discord", "instacart", "doordash",
    "affirm", "brex", "plaid", "chime", "gusto", "flexport", "verkada", "scaleai", "cohere", "mistral",
    "groww", "zeta", "swiggy", "cred", "browserstack", "freshworks", "druva", "icertis", "uniphore")] + \
    [("ashby", s) for s in ("openai", "notion", "ramp", "perplexity", "linear", "replit", "cursor", "vercel",
                            "supabase", "elevenlabs", "harvey", "deel", "rippling", "sarvam", "krutrim")] + \
    [("lever", s) for s in ("palantir", "cred", "meesho", "zepto", "dream11", "spotify", "netflix")]


@dataclass
class I:
    company: str
    company_type: str
    funding: str
    funding_evidence: str
    title: str
    role_group: str
    category: str
    location: str
    ppo: str
    stipend: str
    duration: str
    grad_year: str
    posted: str
    url: str
    source: str
    verified_on_company_site: str
    checked_at: str


def is_tech_intern(title: str) -> bool:
    t = title or ""
    return bool(INTERN.search(t)) and bool(TECH.search(t)) and not NOT_TECH.search(t)


def category(location: str, remote: bool, description: str, title: str) -> str | None:
    loc = location or ""
    in_india = bool(INDIA.search(loc))
    is_remote = remote or bool(REMOTE.search(loc))
    if in_india:
        return "India"
    if is_remote and g.eligible(loc, description or "", title):
        return "Remote — global"
    return None          # remote fenced to another country, or on-site abroad


def role_group(title: str) -> str:
    t = title or ""
    if re.search(r"(?i)\bai\b|\bml\b|machine learning|gen ?ai|generative|\bllm|nlp|computer vision|deep learning|"
                 r"applied scien|research scien|agent|forward deployed|\bfde\b", t):
        return "AI / ML / GenAI / FDE"
    if re.search(r"(?i)devops|\bsre\b|cloud|platform|infrastructure", t):
        return "DevOps / Cloud / Platform"
    if re.search(r"(?i)data scien|data engineer", t):
        return "Data"
    return "Software / SDE"


def details(text: str) -> tuple[str, str, str]:
    """(ppo, duration, grad_year) from a description."""
    t = text or ""
    m = PPO.search(t)
    ppo = "yes (posting mentions: \"" + m.group(0)[:40] + "\")" if m else "not mentioned"
    d = DURATION.search(t)
    dur = (f"{d.group(1)}-{d.group(2)} {d.group(3)}" if d and d.group(2) else f"{d.group(1)} {d.group(3)}") \
        if d and int(d.group(1)) <= 24 else ""
    gy = GRAD.search(t)
    return ppo, dur, (gy.group(1) or gy.group(2)) if gy else ""


def make(company, title, location, remote, desc, url, source, verified, stamp, stipend="", posted="",
         stats=None, company_type="") -> I | None:
    st = stats if stats is not None else {}

    def no(why):
        st[why] = st.get(why, 0) + 1
        return None

    company, title = (company or "").strip(), re.sub(r"\s+", " ", title or "").strip()
    if not company or not title or not url:
        return no("incomplete")
    if h.GIG.search(company) or h._NOT_EMPLOYER.search(company) or AGENCY.search(company):
        return no("agency / gig / NGO")
    if not is_tech_intern(title):
        return no("not a software / AI internship")
    if rb.blocked_by_clearance(title + ". " + (desc or "")):
        return no("clearance / citizenship")
    cat = category(location, remote, desc, title)
    if not cat:
        return no("remote fenced to another country, or on-site abroad")
    if cat == "Remote — global" and [t for t in h.tags(title) if t not in ("Worldwide", "India", "APAC")]:
        return no("remote fenced to another country, or on-site abroad")      # "Intern 2027 (USA)"
    ppo, dur, gy = details(desc)
    return I(company, company_type, "", "", title, role_group(title) + (" (PhD)" if SENIOR_INTERN.search(title) else ""),
             cat, location or ("Remote" if remote else ""), ppo, stipend, dur, gy, posted, url, source, verified, stamp)


# ---------------------------------------------------------------- sources


def src_amazon(http, stamp, st) -> list[I]:
    out, seen = [], set()
    for q in ("intern", "internship", "software development engineer intern", "machine learning intern",
              "applied scientist intern", "data scientist intern"):
        for loc in ("India", ""):
            for off in range(0, 1000, 100):
                try:
                    d = http.get("https://www.amazon.jobs/en/search.json",
                                 params={"base_query": q, "loc_query": loc, "result_limit": 100, "offset": off}).json()
                except Exception:  # noqa: BLE001
                    break
                jobs = d.get("jobs") or []
                for j in jobs:
                    url = "https://www.amazon.jobs" + (j.get("job_path") or "")
                    if url in seen:
                        continue
                    seen.add(url)
                    desc = " ".join(str(j.get(k) or "") for k in ("description", "basic_qualifications",
                                                                   "preferred_qualifications"))
                    desc = html_to_text(desc, limit=8000)
                    loc_txt = j.get("normalized_location") or j.get("location") or ""
                    x = make(j.get("company_name") or "Amazon", j.get("title"), loc_txt,
                             bool(re.search(r"(?i)virtual|remote", loc_txt)), desc, url, "amazon.jobs", "yes", stamp,
                             posted=j.get("posted_date") or "", stats=st, company_type="Big tech")
                    if x:
                        x.company = "Amazon" if not x.company or "amazon" in x.company.lower() else x.company
                        out.append(x)
                if len(jobs) < 100:
                    break
    log.info("amazon: %d", len(out))
    return out


def src_google(http, stamp, st) -> list[I]:
    out, seen = [], set()
    for q, loc in (("intern", "India"), ("internship", "India"), ("student researcher", "India"),
                   ("intern", "Remote")):
        for page in range(1, 12):
            try:
                t = http.get("https://www.google.com/about/careers/applications/jobs/results",
                             params={"q": q, "location": loc, "page": page}).text
            except Exception:  # noqa: BLE001
                break
            i = t.find("AF_initDataCallback({key: 'ds:1'")
            seg = t[i:t.find("</script>", i)] if i > 0 else ""
            rows = list(re.finditer(r'\["(\d{15,})","((?:[^"\\]|\\.)*)","https://www\.google\.com/about/careers', seg))
            new = 0
            for k, m in enumerate(rows):
                jid = m.group(1)
                if jid in seen:
                    continue
                seen.add(jid)
                new += 1
                chunk = seg[m.end(): rows[k + 1].start() if k + 1 < len(rows) else len(seg)]
                chunk = chunk.encode().decode("unicode_escape", errors="ignore")
                title = htmlmod.unescape(m.group(2).encode().decode("unicode_escape", errors="ignore"))
                locs = re.findall(r'"([A-Z][A-Za-z .\-]{1,40}, (?:[A-Za-z .\-]{1,30}, )?[A-Z][A-Za-z .]{1,30})"', chunk)
                loc_txt = "; ".join(dict.fromkeys(locs[:4])) or loc
                desc = html_to_text(htmlmod.unescape(chunk), limit=8000)
                x = make("Google", title, loc_txt, bool(re.search(r"(?i)remote", loc_txt)), desc,
                         f"https://www.google.com/about/careers/applications/jobs/results/{jid}", "google careers",
                         "yes", stamp, stats=st, company_type="Big tech")
                if x:
                    out.append(x)
            if not new:
                break
            time.sleep(0.8)
    log.info("google: %d", len(out))
    return out


def board_interns(http, ats, slug, name, via, stamp, st, company_type="") -> list[I]:
    rows = h.read_board(http, ats, slug)
    out = []
    for r in rows:
        if not INTERN.search(r.get("title") or ""):
            continue
        x = make(name, r["title"], r.get("location") or "", bool(r.get("remote")), r.get("description") or "",
                 r["url"], via, "yes", stamp, stipend=r.get("pay") or "", posted=r.get("posted") or "",
                 stats=st, company_type=company_type)
        if x:
            out.append(x)
    return out


def src_boards(http, stamp, st, workers) -> list[I]:
    """Big-tech boards + every startup board from the Agent Reach / keyless discovery + intern searches."""
    boards = {(a, s.lower()): "big tech board" for a, s in BIGTECH_BOARDS}
    for k, v in h.discover_boards(2).items():
        boards.setdefault(k, v)
    qs = [f"site:{host} {r} intern {p}" for host in h.HOSTS.values()
          for r in ("software engineering", "AI", "machine learning", "SDE", "data science", "backend")
          for p in ("India", "Bengaluru", "remote")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for res in pool.map(lambda q: web.search(q, 10, only=web.KEYLESS), qs):
            for hit in res.get("results") or []:
                b = h.board_of(hit.get("url") or "")
                if b:
                    boards.setdefault((b[0], b[1].lower()), "agent-reach intern search")
    log.info("boards to read: %d", len(boards))

    def one(key):
        ats, slug = key
        rows = h.read_board(http, ats, slug)
        if not rows or not any(INTERN.search(r.get("title") or "") for r in rows):
            return []
        name = (rows[0].get("_name") if ats == "workable" else None) or board_name(ats, slug)
        if not name:
            return []
        ctype = "Big tech" if boards[key] == "big tech board" or is_big(name) else ""
        return board_interns(http, ats, slug, name, f"company board ({ats})", stamp, st, ctype)

    out: list[I] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(one, k) for k in boards]):
            out += f.result()
    log.info("boards: %d", len(out))
    return out


_HIRING = re.compile(r"^\s*(?P<company>.+?)\s+hiring\s+(?P<title>.+?)\s+in\s+(?P<place>.+?)\s*(?:\|\s*LinkedIn)?\s*$", re.I)


def src_linkedin(http, stamp, st, workers) -> list[I]:
    qs = [f"{r} intern {p}" for r in ("software engineering", "AI", "machine learning", "SDE", "data science",
                                       "generative AI", "backend", "full stack")
          for p in ("India", "Bengaluru", "Hyderabad", "remote")]
    listings: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for r in pool.map(lambda q: h.reach_patient("linkedin", "jobs", q, 10), qs):
            for it in r["items"] if r["ok"] else []:
                m = _HIRING.match(it.get("title") or "")
                if m:
                    listings.setdefault(m.group("company").strip(), []).append(
                        {"title": m.group("title").strip(), "place": m.group("place").strip(),
                         "url": (it.get("url") or "").split("?")[0], "text": it.get("text") or ""})
    log.info("linkedin: %d companies with intern listings", len(listings))

    def one(company):
        found = h.find_board(http, company, False)
        if found:
            ats, slug, _ = found
            rows = board_interns(http, ats, slug, company, "agent-reach linkedin -> company board", stamp, st,
                                 "Big tech" if is_big(company) else "")
            if rows:
                return rows
        out = []
        for l in listings[company]:
            x = make(company, l["title"], l["place"], bool(REMOTE.search(l["title"] + " " + l["place"])),
                     l["text"], l["url"], "linkedin (public, via agent-reach)", "no (LinkedIn public listing)",
                     stamp, stats=st, company_type="Big tech" if is_big(company) else "")
            if x:
                out.append(x)
        return out

    out: list[I] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(one, c) for c in listings]):
            out += f.result()
    log.info("linkedin: %d", len(out))
    return out


def src_himalayas(http, stamp, st) -> list[I]:
    out, seen = [], set()
    for q in ("intern", "internship", "software intern", "AI intern", "machine learning intern",
              "engineering intern", "developer intern", "data science intern"):
        for page in range(1, 11):
            try:
                d = http.get("https://himalayas.app/jobs/api/search", params={"q": q, "country": "India", "page": page}).json()
            except Exception:  # noqa: BLE001
                break
            js = d.get("jobs") or []
            for j in js:
                url = j.get("applicationLink") or j.get("guid")
                if not url or url in seen:
                    continue
                seen.add(url)
                where = [str(x) for x in (j.get("locationRestrictions") or [])]
                loc = "Remote — " + (", ".join(where) if where else "Worldwide")
                desc = html_to_text(j.get("description") or j.get("excerpt") or "", limit=8000)
                lo, hi, cur = j.get("minSalary"), j.get("maxSalary"), j.get("currency") or ""
                x = make(j.get("companyName"), j.get("title"), loc, True, desc, url, "himalayas",
                         "no (job board listing)", stamp, stipend=f"{cur} {lo or ''}-{hi or ''}".strip() if (lo or hi) else "",
                         stats=st)
                if x:
                    out.append(x)
            if len(js) < 20:
                break
            time.sleep(0.4)
    log.info("himalayas: %d", len(out))
    return out


def src_wwr(http, stamp, st) -> list[I]:
    import feedparser
    out, seen = [], set()
    for f in g._WWR_FEEDS:
        try:
            text = http.get(f"https://weworkremotely.com/{f}.rss").text
        except Exception:  # noqa: BLE001
            continue
        region_of = {link.strip(): reg for reg, link in
                     re.findall(r"<item>.*?<region>(.*?)</region>.*?<link>(.*?)</link>", text, re.S)}
        for e in feedparser.parse(text).entries:
            link = (e.get("link") or "").strip()
            company, _, title = (e.get("title") or "").partition(":")
            if link in seen or not title:
                continue
            seen.add(link)
            reg = region_of.get(link) or ""
            x = make(company, title, f"Remote — {reg}" if reg else "Remote", True,
                     html_to_text(e.get("summary") or "", limit=8000), link, "weworkremotely",
                     "no (job board listing)", stamp, stats=st)
            if x:
                out.append(x)
    log.info("wwr: %d", len(out))
    return out


def src_freehire(stamp, st) -> list[I]:
    from jobhunter.scrapers import freehire
    from jobhunter.scrapers.base import make_client

    async def go():
        async with make_client() as http:
            return await freehire.fetch(http, [])
    try:
        raws = asyncio.run(go())
    except Exception as e:  # noqa: BLE001
        log.warning("freehire failed: %s", e)
        return []
    out = []
    for r in raws:
        x = make(r.company_name, r.title, r.location or "", r.remote, r.description or "", r.url, "freehire",
                 "no (job board listing)", stamp, stipend=r.salary_raw or "",
                 posted=r.posted_at.strftime("%Y-%m-%d") if r.posted_at else "", stats=st)
        if x:
            out.append(x)
    log.info("freehire: %d", len(out))
    return out


_ISH_CATS = ["artificial-intelligence-ai-internship", "machine-learning-internship", "computer-science-internship",
             "software-development-internship", "web-development-internship", "data-science-internship",
             "full-stack-development-internship", "backend-development-internship", "front-end-development-internship",
             "python-django-internship", "android-app-development-internship", "work-from-home-computer-science-internships",
             "deep-learning-internship", "natural-language-processing-nlp-internship", "flutter-development-internship",
             "node-js-development-internship", "react-native-development-internship", "cloud-computing-internship"]


def src_internshala(http, stamp, st) -> list[I]:
    out, seen = [], set()
    for cat in _ISH_CATS:
        for page in range(1, 6):
            path = f"https://internshala.com/internships/{cat}/" + (f"page-{page}/" if page > 1 else "")
            try:
                r = http.get(path)
            except Exception:  # noqa: BLE001
                break
            if r.status_code != 200:
                break
            cards = re.split(r'(?=id="individual_internship_\d+")', r.text)[1:]
            new = 0
            for c in cards:
                href = re.search(r"data-href='([^']+)'", c) or re.search(r'href="(/internship/detail/[^"]+)"', c)
                if not href:
                    continue
                url = "https://internshala.com" + href.group(1)
                if url in seen:
                    continue
                seen.add(url)
                new += 1
                title = re.search(r'id="job_title"[^>]*>([^<]+)<', c)
                comp = re.search(r'<p class="company-name">\s*([^<]+?)\s*</p>', c)
                locs = re.findall(r'<a[^>]*>([^<]{2,40})</a>', (re.search(r'class="row-1-item locations".*?</div>', c, re.S)
                                                                 or re.search(r'', '')).group(0))
                stipend = re.search(r'''class=["']stipend["']>\s*([^<]+?)\s*<''', c)
                dur = re.search(r'ic-16-calendar"></i>\s*<span>\s*([^<]+?)\s*<', c)
                loc = ", ".join(l.strip() for l in locs) or "India"
                x = make(htmlmod.unescape(comp.group(1)) if comp else "", htmlmod.unescape(title.group(1)) + " Intern"
                         if title and not INTERN.search(title.group(1)) else (htmlmod.unescape(title.group(1)) if title else ""),
                         loc + ("" if INDIA.search(loc) else ", India"), bool(REMOTE.search(loc)), "", url,
                         "internshala", "no (job board listing)", stamp,
                         stipend=htmlmod.unescape(stipend.group(1)) if stipend else "", stats=st)
                if x:
                    if stipend and re.search(r"(?i)unpaid", stipend.group(1)):
                        st["unpaid"] = st.get("unpaid", 0) + 1
                        continue
                    x.duration = dur.group(1) if dur else x.duration
                    out.append(x)
            if not new:
                break
            time.sleep(1.0)
    log.info("internshala: %d", len(out))
    return out


# ---------------------------------------------------------------- funding (startups only), proved not guessed

_ROUND = re.compile(r"(?i)\bseries\s+([a-h])\b")


def clean_name(c: str) -> str:
    """The company's name without legal suffixes, "(YC W23)", "Job Board" — what a news headline would say."""
    n = re.sub(r"\(.*?\)", " ", c or "")
    n = re.sub(r"(?i)\b(private|pvt\.?|limited|ltd\.?|inc\.?|llc|llp|gmbh|pte|corp\.?|corporation|co\.|"
               r"job board|careers|jobs)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip(" .,-")


def is_big(c: str) -> bool:
    """Big tech / famous only on an exact name match — "Confluent Solutions" is not Confluent."""
    hit = admission.famous(clean_name(c))
    if not hit:
        return False
    entry = hit[1].lstrip("=")
    return h._norm_name(clean_name(c)) == h._norm_name(entry)
_SEED = re.compile(r"(?i)\b(pre-?seed|seed)\s+(?:round|funding)\b|\braises?\b[^.]{0,40}\bseed\b")


def funding(companies: list[str], workers: int) -> dict[str, tuple[str, str]]:
    """company -> (label, evidence url)."""
    out: dict[str, tuple[str, str]] = {}
    key = h._norm_name
    try:
        yc = httpx.get("https://yc-oss.github.io/api/companies/all.json", timeout=60).json()
    except Exception:  # noqa: BLE001
        yc = []
    yc_by = {key(c.get("name") or ""): c for c in yc}
    try:
        from jobhunter.scrapers import funding_rss
        news = funding_rss.fetch()
    except Exception as e:  # noqa: BLE001
        log.warning("funding feeds failed: %s", e)
        news = []
    news_by = {}
    for n in news:
        nm = n.get("name") or n.get("company") or ""
        news_by[key(nm)] = n
    todo = []
    for c in companies:
        k = key(c)
        n = news_by.get(k)
        y = yc_by.get(k)
        stage = (n or {}).get("stage") or ""
        if "series" in stage:
            out[c] = (f"Series {stage.split()[-1].upper()} (funding news)", n.get("url") or "")
        elif "seed" in stage:
            out[c] = ("Seed only (below Series A) (funding news)", n.get("url") or "")
        elif y and y.get("stage") == "Growth":
            out[c] = ("Series A+ (YC: Growth stage)", y.get("url") or "")
        else:
            todo.append(c)

    def look(c):
        try:
            res = web.search(f"{c} raises Series A funding", 8, only=web.KEYLESS)
        except Exception:  # noqa: BLE001
            return c, None
        # 2026-12-03: the first version took any hit containing the company's FIRST word, and credited
        # Philips, Otis, GE HealthCare and WEX with other startups' rounds. Now the company's full name must
        # sit right next to the raise in the same sentence: "<Name> raises $6M Series A", "<Name>'s Series B".
        name = clean_name(c)
        if len(name) < 3:
            return c, None
        # the name, case-insensitively, but not run on into a longer capitalised name ("Fox" in "Fox Robotics")
        nm = rf"(?i:{re.escape(name)})(?!\s+[A-Z])"
        gap = r"(?:[^.]|\.(?=\d)){0,60}?"          # same sentence; "$8.5M" does not end it
        # only "<Name> raises … Series X": the reversed "Series B … of <Name>" credited Johnson Controls with
        # Armada's round, so it is gone
        near = re.compile(rf"\b{nm}\b(?:'s)?{gap}\b(?i:raises?|raised|secures?|secured|closes?|closed|bags?|lands?|"
                          rf"announces?)\b{gap}\b(?i:series)\s+([A-Ha-h])\b")
        seed = re.compile(rf"\b{nm}\b{gap}\b(?i:raises?|raised|secures?|closes?)\b{gap}\b(?i:pre-?seed|seed)\b")
        slug = re.sub(r"[^a-z0-9]", "", name.lower())

        def about_them(hit) -> bool:
            """The evidence page itself is about this company: its headline starts with the name, or its link
            names the company BEFORE any funding words ("cloudsek-raises", not "armada-…-series-b-johnson-…")."""
            head = (hit.get("title") or "").strip().lower()
            if head.startswith(name.lower()):
                return True
            raw = (hit.get("url") or "").lower()
            path = re.sub(r"[^a-z0-9]", "", raw.split("//", 1)[-1])
            at = path.find(slug)
            if at < 0:
                return False
            money = re.search(r"series|raise|secure|fund|round", path)
            return money is None or at < money.start()

        top_round, top_url, seed_url = "", "", ""
        for hit in res.get("results") or []:
            if not about_them(hit):
                continue
            blob = f"{hit.get('title') or ''}. {hit.get('snippet') or ''}"
            for m in near.finditer(blob):
                letter = m.group(1).upper()
                if letter > top_round:
                    top_round, top_url = letter, hit["url"]
            if not seed_url and seed.search(blob):
                seed_url = hit["url"]
        if top_round:
            host = re.sub(r"^https?://(www\.)?", "", top_url).split("/")[0]
            return c, (f"Series {top_round} (web: {host})", top_url)
        if seed_url:
            return c, ("Seed only (below Series A)", seed_url)
        if yc_by.get(key(c)):
            return c, ("YC-backed, early stage (round not proved)", yc_by[key(c)].get("url") or "")
        return c, None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for c, best in pool.map(look, todo):
            if best:
                out[c] = best
    return out


# ---------------------------------------------------------------- run


def still_ok(x: I, st: dict) -> bool:
    """Today's title / company / remote rules, re-applied to a row collected earlier (--rerank)."""
    if not is_tech_intern(x.title):
        st["not a software / AI internship"] = st.get("not a software / AI internship", 0) + 1
        return False
    if h.GIG.search(x.company) or h._NOT_EMPLOYER.search(x.company) or AGENCY.search(x.company):
        st["agency / gig / NGO"] = st.get("agency / gig / NGO", 0) + 1
        return False
    if x.category == "Remote — global" and [t for t in h.tags(x.title) if t not in ("Worldwide", "India", "APAC")]:
        st["remote fenced to another country, or on-site abroad"] = st.get(
            "remote fenced to another country, or on-site abroad", 0) + 1
        return False
    return True


def run(target: int, per_company: int, workers: int, funding_max: int, rerank: bool = False) -> dict:
    t0 = time.time()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    st: dict[str, int] = {}
    http = httpx.Client(headers=UA, timeout=30, follow_redirects=True)
    reach.RATE_LIMIT_COOLDOWN_S, reach.COOLDOWN_S = 120.0, 90.0

    if rerank:
        # re-apply the rules and the funding check to everything the last run collected, without scraping again
        day = datetime.now().strftime("%Y-%m-%d")
        prior = json.loads((OUT_DIR / f"internships_{day}.json").read_text(encoding="utf-8"))
        found = []
        for row in prior["all"]:
            x = I(**row)
            x.company = re.sub(r"(?i)\s+job board$", "", x.company).strip()
            x.company_type = "Big tech" if x.source in ("amazon.jobs", "google careers") else ""
            x.funding = x.funding_evidence = ""
            if still_ok(x, st):
                found.append(x)
        per_source = {"rerank of the last run": len(found)}
        return finish(found, per_source, st, http, target, per_company, funding_max, t0)

    jobs = {
        "amazon": lambda: src_amazon(http, stamp, st), "google": lambda: src_google(http, stamp, st),
        "boards": lambda: src_boards(http, stamp, st, workers), "linkedin": lambda: src_linkedin(http, stamp, st, 4),
        "himalayas": lambda: src_himalayas(http, stamp, st), "wwr": lambda: src_wwr(http, stamp, st),
        "freehire": lambda: src_freehire(stamp, st), "internshala": lambda: src_internshala(http, stamp, st),
    }
    found: list[I] = []
    per_source: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futs = {pool.submit(fn): name for name, fn in jobs.items()}
        for f in as_completed(futs):
            try:
                rows = f.result()
            except Exception as e:  # noqa: BLE001
                log.exception("source %s failed", futs[f])
                st[f"source failed: {futs[f]}"] = 1
                rows = []
            per_source[futs[f]] = len(rows)
            found += rows
    return finish(found, per_source, st, http, target, per_company, funding_max, t0)


def finish(found, per_source, st, http, target, per_company, funding_max, t0) -> dict:
    # dedup: same company + title + category; prefer the company-site copy
    best: dict[str, I] = {}
    for x in found:
        k = norm.fingerprint(x.company, x.title) + "|" + x.category
        if k not in best or (x.verified_on_company_site == "yes" and best[k].verified_on_company_site != "yes"):
            best[k] = x
    pool_ = list(best.values())

    # company type + funding for the startups
    for x in pool_:
        if not x.company_type:
            x.company_type = "Big tech" if is_big(x.company) else "Startup / company"
    startups = sorted({x.company for x in pool_ if x.company_type != "Big tech" and x.source != "internshala"},
                      key=lambda c: -sum(1 for x in pool_ if x.company == c))[:funding_max]
    fund = funding(startups, 2)
    for x in pool_:
        if x.company_type == "Big tech":
            x.funding = "Big tech / public or late stage"
        elif x.company in fund:
            x.funding, x.funding_evidence = fund[x.company]
        else:
            x.funding = "funding unknown"
        if x.company_type != "Big tech":
            # seed first: "Seed only (below Series A)" contains the words "Series A"
            x.company_type = ("Startup, seed" if x.funding.startswith("Seed")
                              else "Startup, Series A+" if re.search(r"^Series [A-H]|Series A\+", x.funding)
                              else "Company, funding unknown")
    http.close()

    type_rank = {"Big tech": 0, "Startup, Series A+": 1, "Company, funding unknown": 2, "Startup, seed": 3}
    role_rank = lambda r: 0 if r.startswith("AI") else 1 if r.startswith("Software") else 2
    ranked = sorted(pool_, key=lambda x: x.posted or "", reverse=True)
    ranked.sort(key=lambda x: role_rank(x.role_group))
    ranked.sort(key=lambda x: not x.ppo.startswith("yes"))
    ranked.sort(key=lambda x: x.verified_on_company_site != "yes")
    ranked.sort(key=lambda x: type_rank.get(x.company_type, 9))
    per: dict[str, int] = {}
    final: list[I] = []
    for x in ranked:
        k = h._norm_name(x.company)
        if per.get(k, 0) >= per_company:
            continue
        per[k] = per.get(k, 0) + 1
        final.append(x)
        if len(final) >= target:
            break
    final.sort(key=lambda x: (x.category != "India", type_rank.get(x.company_type, 9)))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    path = OUT_DIR / f"internships_{day}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(I.__dataclass_fields__))
        w.writeheader()
        for x in final:
            w.writerow(asdict(x))
    count = lambda f: dict(sorted(__import__("collections").Counter(f(x) for x in final).items(), key=lambda kv: -kv[1]))
    summary = {
        "written": len(final), "target": target, "csv": str(path), "companies": len(per),
        "found_per_source": per_source, "unique_before_cap": len(pool_),
        "by_category": count(lambda x: x.category), "by_company_type": count(lambda x: x.company_type),
        "by_role": count(lambda x: x.role_group), "ppo_mentioned": sum(x.ppo.startswith("yes") for x in final),
        "verified_on_company_site": sum(x.verified_on_company_site == "yes" for x in final),
        "dropped": dict(sorted(st.items(), key=lambda kv: -kv[1])),
        "minutes": round((time.time() - t0) / 60, 1),
    }
    (OUT_DIR / f"internships_{day}.json").write_text(
        json.dumps({"summary": summary, "postings": [asdict(x) for x in final],
                    "all": [asdict(x) for x in ranked]}, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", type=int, default=500)
    ap.add_argument("--per-company", type=int, default=10)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--funding-max", type=int, default=150, help="startups whose funding round is searched for")
    ap.add_argument("--rerank", action="store_true",
                    help="re-apply the rules and funding check to today's collected internships, without scraping")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(json.dumps(run(a.target, a.per_company, a.workers, a.funding_max, a.rerank), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
