"""International remote postings, found through Agent Reach and proved open on the company's own board.

2026-12-02, Tejmul: "through agent reach … scrape 500 international postings from different countries —
usa, uk, canada, netherlands, singapore and all — with remote job offerings for me; roles are sde, devops,
full stack, backend engineer, ai engineer, ai product engineer, fde, harness engineer, all roles I am able
to work … check the company's website if the posting is open."

    1. DISCOVER (Agent Reach, in parallel)
       linkedin   `agent-reach linkedin jobs "<role> remote <country>" --backend public-web` — which
                  companies are hiring remotely for what (public pages, no session)
       web        research.web.search(): `agent-reach web search` beside the keyless DuckDuckGo/Startpage
                  chain, asking for ATS boards (Greenhouse, Lever, Ashby, Workable) with remote roles
    2. PROVE OPEN — every posting must be live on the company's OWN applicant-tracking board right now
       (the public board API). A LinkedIn listing only leads us to the company: its board is found
       (slug tried against the board APIs, the board's own name must match the company; else a search
       for the company's careers page) and read. A listing we cannot find on the company's board is
       NOT in the output — "open" means open where the company itself says so.
    3. KEEP — remote in the posting's own fields; a software / AI title; not explicitly senior; no
       clearance or citizenship requirement; not a gig marketplace; stated pay >= $50k/yr where stated.
    4. LABEL — can it be done from India (normalize.remote_from_india: worldwide / APAC / India named),
       or is it fenced to a country or region (that usually needs local work authorisation or an EOR).
    5. RANK and write data/remote_intl/remote_intl_<date>.csv (+ .json): open-to-India first, AI roles
       first, newest first; at most `--per-company` postings per company.

Nothing here writes a company, a person or an address to the database; it reads public boards only.

    uv run python scripts/remote_intl_hunt.py --target 500
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jobhunter import normalize as norm  # noqa: E402
from jobhunter import remote_boards as rb  # noqa: E402
from jobhunter.india_boards import board_name  # noqa: E402
from jobhunter.remote import GIG  # noqa: E402
from jobhunter.research import reach, web  # noqa: E402
from jobhunter.scrapers.base import html_to_text  # noqa: E402
from jobhunter.scrapers.careers_ats import ATS_PATTERNS, _NOT_A_SLUG  # noqa: E402

log = logging.getLogger("remote_intl")

OUT_DIR = ROOT / "data" / "remote_intl"
UA = {"User-Agent": "Mozilla/5.0 (compatible; jobhunter/1.0; +public job boards)"}
BOARDS = ("greenhouse", "lever", "ashby", "workable")

ROLES = [
    "software engineer", "backend engineer", "full stack engineer", "devops engineer", "site reliability engineer",
    "platform engineer", "AI engineer", "machine learning engineer", "AI product engineer",
    "forward deployed engineer", "LLM engineer", "founding engineer", "product engineer", "data engineer",
    "AI agent engineer",
]
PLACES = ["United States", "United Kingdom", "Canada", "Netherlands", "Singapore", "Germany", "Ireland",
          "Australia", "Europe", "worldwide"]
HOSTS = {"ashby": "jobs.ashbyhq.com", "greenhouse": "boards.greenhouse.io", "lever": "jobs.lever.co"}

# ---------------------------------------------------------------- what a wanted posting looks like

_EXTRA_ROLE = re.compile(r"(?i)forward[- ]deployed|\bfde\b|product engineer|harness|applied ai|\bai\b|\bllm\b|"
                         r"\bagent|machine learning|\bml\b|founding engineer|member of technical staff|\bmts\b|"
                         r"\bsde\b|\bswe\b|devops|\bsre\b|site reliability|platform engineer|infrastructure engineer|"
                         r"full[- ]?stack|back[- ]?end|front[- ]?end|software (?:engineer|developer)|data engineer|"
                         r"cloud engineer|solutions engineer|developer")
# an engineering noun is required: "AI" alone let sellers, strategists and trainers through (first run)
_ENG = re.compile(r"(?i)engineer|developer|\bsde\b|\bswe\b|programmer|member of technical staff|\bmts\b|"
                  r"\bbuilders?\b|devops|\bsre\b")
_NOT_ROLE = re.compile(r"(?i)\b(sales|seller|account (?:exec|manager)|recruit|talent|marketing|designer|legal|counsel|"
                       r"finance|accountant|support|customer|success|solutions? engineer|pre-?sales|strategist|"
                       r"analyst|specialist|consultant|partner|ceo|co-?founder|writer|tutor|annotat|rater|"
                       r"evaluat\w*|trainer|training|content|expert|contractor|contract|freelance\w*|teacher|nurse|"
                       r"physician|manager|director|head of|vice president|vp|chief|relations|advocate|evangelist|"
                       r"security|threat|cyber|appsec|privacy|penetration|qa|quality|test|tester|testing|"
                       r"it|endpoint|network|servicenow|salesforce|netsuite|sap|jira|mission engineer|"
                       r"field (?:deployment|engineer|service|applications?)|devrel|seo|compliance|people systems|unix|"
                       r"sailpoint|exposure|secops|sase|r&d|fluid|mechanics?|mechanical|electrical|hardware|"
                       r"civil|chemical|firmware|embedded|fire protection|design for manufacturing)\b")
_SENIOR_PLUS = re.compile(r"(?i)\b(lead|(?<!technical )staff|principal|head|architect|director|manager|vp|chief|"
                          r"iii|iv|l[5-9]|senior|sr)\b")
_HYBRID_TITLE = re.compile(r"(?i)\b(hybrid|on-?site|in-?office|in office)\b")
# staffing agencies, aggregators and annotation marketplaces that post other people's jobs (first run)
_NOT_EMPLOYER = re.compile(r"(?i)\b(innodata|welo|jobgether|weekday|distantjob|gofasti|lingaro|crossing hurdles|"
                           r"alignerr|dataannotation|appen|telus|lionbridge|x-team|hirequotient|uplers|hirist|"
                           r"talentxo|recrew|remotebase|arc\.dev|lemon\.io|gun\.io|proxify|terminal)\b")
_AI = re.compile(r"(?i)\bai\b|\bml\b|\bllm|machine learning|forward[- ]deployed|\bfde\b|agent|applied|genai|"
                 r"generative|harness|inference|model")
_INFRA = re.compile(r"(?i)devops|\bsre\b|site reliability|platform|infrastructure|cloud")

# country / region tags read from a posting's location text
_PLACE_TAGS: list[tuple[str, re.Pattern]] = [
    ("Worldwide", re.compile(r"(?i)worldwide|anywhere|\bglobal\b|international")),
    ("India", re.compile(r"(?i)\bindia\b|bengaluru|bangalore|hyderabad|pune|delhi|mumbai|chennai")),
    ("APAC", re.compile(r"(?i)\bapac\b|asia")),
    ("United States", re.compile(r"(?i)united states|\busa?\b|\bu\.s\.|america\b|new york|san francisco|"
                                 r"seattle|austin|boston|chicago|california|texas|\bnyc\b|\bsf\b|denver|atlanta")),
    ("Canada", re.compile(r"(?i)canada|toronto|vancouver|montreal|ontario")),
    ("United Kingdom", re.compile(r"(?i)united kingdom|\buk\b|england|london|manchester|scotland|edinburgh")),
    ("Netherlands", re.compile(r"(?i)netherlands|amsterdam|rotterdam|utrecht|holland")),
    ("Singapore", re.compile(r"(?i)singapore")),
    ("Germany", re.compile(r"(?i)germany|berlin|munich|münchen|hamburg|deutschland")),
    ("Ireland", re.compile(r"(?i)ireland|dublin")),
    ("Australia", re.compile(r"(?i)australia|sydney|melbourne")),
    ("Europe", re.compile(r"(?i)europe|\beu\b|emea|cet|\bcest\b")),
    ("Spain", re.compile(r"(?i)spain|madrid|barcelona")),
    ("France", re.compile(r"(?i)france|paris")),
    ("Poland", re.compile(r"(?i)poland|warsaw|krak")),
    ("Portugal", re.compile(r"(?i)portugal|lisbon")),
    ("Switzerland", re.compile(r"(?i)switzerland|zurich|zürich|geneva")),
    ("Sweden", re.compile(r"(?i)sweden|stockholm")),
    ("Israel", re.compile(r"(?i)israel|tel aviv")),
    ("UAE", re.compile(r"(?i)\buae\b|dubai|abu dhabi|united arab emirates")),
    ("Japan", re.compile(r"(?i)japan|tokyo")),
    ("LATAM", re.compile(r"(?i)latam|latin america|brazil|mexico|argentina|colombia")),
    ("Americas", re.compile(r"(?i)americas|north america|\bamer\b|\bnoram\b")),
]
_USD = re.compile(r"(?i)\$\s?(\d{2,3})(?:[,.]?(\d{3}))?\s*(k)?")


@dataclass
class Posting:
    company: str
    title: str
    url: str
    location: str
    remote_from_india: bool
    eligibility: str
    countries: str
    role_group: str
    pay: str = ""
    posted: str = ""
    board: str = ""
    board_url: str = ""
    found_via: str = ""
    verified_open_at: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 1. discovery through Agent Reach

_HIRING = re.compile(r"^\s*(?P<company>.+?)\s+hiring\s+(?P<title>.+?)\s+in\s+(?P<place>.+?)\s*(?:\|\s*LinkedIn)?\s*$", re.I)


def board_of(url: str) -> tuple[str, str] | None:
    """(ats, slug) for a board URL, or None."""
    for ats, rx in ATS_PATTERNS:
        if ats not in BOARDS:
            continue
        m = rx.search(url or "")
        if m:
            slug = m.group(1).strip("/.").split("?")[0]
            if slug and slug.lower() not in _NOT_A_SLUG and len(slug) > 1 and slug.lower() not in ("embed", "jobs"):
                return ats, slug
    return None


def reach_patient(channel: str, action: str, q: str, limit: int, tries: int = 4) -> dict:
    """reach.call, but a batch run waits out a short cooldown instead of losing the query."""
    r = {"ok": False, "items": [], "error": "not run"}
    for _ in range(tries):
        r = reach.call(channel, action, q, limit=limit)
        if r["ok"] or "cooling" not in (r.get("error") or ""):
            return r
        time.sleep(reach.RATE_LIMIT_COOLDOWN_S / 2)
    return r


def discover_linkedin(workers: int) -> dict[str, dict]:
    """company -> {titles, places, queries}: who LinkedIn's public pages say is hiring remotely."""
    qs = [f"{r} remote {p}" for p in PLACES for r in ROLES]
    out: dict[str, dict] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(reach_patient, "linkedin", "jobs", q, 10): q for q in qs}
        for f in as_completed(futs):
            done += 1
            r = f.result()
            for it in r["items"] if r["ok"] else []:
                m = _HIRING.match(it.get("title") or "")
                if not m:
                    continue
                c = m.group("company").strip()
                if not c or GIG.search(c) or _NOT_EMPLOYER.search(c):
                    continue
                d = out.setdefault(c, {"titles": set(), "places": set()})
                d["titles"].add(m.group("title").strip())
                d["places"].add(m.group("place").strip())
            if done % 25 == 0:
                log.info("linkedin: %d/%d queries, %d companies", done, len(qs), len(out))
    log.info("linkedin: %d companies hiring remotely", len(out))
    return out


def discover_boards(workers: int) -> dict[tuple[str, str], str]:
    """(ats, slug) -> the query that found it: ATS boards with remote software roles, from the parallel
    search (Agent Reach web search + the keyless DuckDuckGo / Startpage chain)."""
    qs = []
    for r in ROLES:
        for host in HOSTS.values():
            for p in ("remote", "remote worldwide", "remote United States", "remote Europe", "remote UK"):
                qs.append(f"site:{host} {r} {p}")
    out: dict[tuple[str, str], str] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(web.search, q, 10, only=web.KEYLESS): q for q in qs}
        for f in as_completed(futs):
            done += 1
            try:
                res = f.result()
            except Exception as e:  # noqa: BLE001
                log.debug("search failed: %s", e)
                continue
            for hit in res.get("results") or []:
                b = board_of(hit.get("url") or "")
                if b:
                    out.setdefault((b[0], b[1].lower()), futs[f])
            if done % 25 == 0:
                log.info("boards: %d/%d searches, %d boards", done, len(qs), len(out))
    log.info("boards: %d company boards found by search", len(out))
    return out


# ---------------------------------------------------------------- 2. read a company's own board


def _get(http: httpx.Client, url: str):
    try:
        r = http.get(url)
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def read_board(http: httpx.Client, ats: str, slug: str) -> list[dict]:
    """Every posting on the board, as {title, url, location, remote, description, posted, pay}."""
    rows: list[dict] = []
    if ats == "greenhouse":
        d = _get(http, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true") or {}
        for j in d.get("jobs") or []:
            loc = ((j.get("location") or {}).get("name") or "").strip()
            offices = ", ".join(o.get("name", "") for o in (j.get("offices") or []) if o.get("name"))
            desc = html_to_text(html.unescape(j.get("content") or ""), limit=6000)
            rows.append({"title": j.get("title") or "", "url": j.get("absolute_url") or "",
                         "location": loc or offices,
                         "remote": bool(re.search(r"(?i)remote", loc or offices))
                         and not re.search(r"(?i)\bhybrid\b", loc or offices),
                         "description": desc, "posted": (j.get("updated_at") or "")[:10], "pay": ""})
    elif ats == "lever":
        d = None
        for host in ("api.lever.co", "api.eu.lever.co"):
            d = _get(http, f"https://{host}/v0/postings/{slug}?mode=json")
            if d:
                break
        for j in d or []:
            cat = j.get("categories") or {}
            locs = cat.get("allLocations") or [cat.get("location") or ""]
            loc = ", ".join(x for x in locs if x)
            wt = (j.get("workplaceType") or "").lower()
            sal = j.get("salaryRange") or {}
            pay = (f"{sal.get('currency', '')} {sal.get('min', '')}-{sal.get('max', '')} {sal.get('interval', '')}".strip()
                   if sal.get("min") or sal.get("max") else "")
            created = j.get("createdAt")
            rows.append({"title": j.get("text") or "", "url": j.get("hostedUrl") or "", "location": loc,
                         "remote": wt == "remote" if wt else bool(re.search(r"(?i)remote", loc)),
                         "description": (j.get("descriptionPlain") or "")[:6000],
                         "posted": datetime.fromtimestamp(created / 1000, timezone.utc).strftime("%Y-%m-%d") if created else "",
                         "pay": pay, "_usd_max": sal.get("max") if (sal.get("currency") or "").upper() == "USD"
                         and "year" in (sal.get("interval") or "") else None})
    elif ats == "ashby":
        d = _get(http, f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true") or {}
        for j in d.get("jobs") or []:
            if j.get("isListed") is False:
                continue
            locs = [j.get("location") or ""] + [s.get("location", "") for s in (j.get("secondaryLocations") or [])]
            country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or "")
            loc = ", ".join(x for x in dict.fromkeys(locs) if x)
            if country and country.lower() not in loc.lower():
                loc = f"{loc} ({country})" if loc else country
            comp = (j.get("compensation") or {})
            rows.append({"title": j.get("title") or "", "url": j.get("jobUrl") or "", "location": loc,
                         # the workplace type wins: OpenAI's London FDE is isRemote=true, workplaceType=Hybrid
                         "remote": ((j.get("workplaceType") or "").lower() == "remote") if j.get("workplaceType")
                         else bool(j.get("isRemote")),
                         "description": (j.get("descriptionPlain") or "")[:6000],
                         "posted": (j.get("publishedAt") or "")[:10],
                         "pay": comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary") or ""})
    elif ats == "workable":
        d = _get(http, f"https://apply.workable.com/api/v1/widget/accounts/{slug}") or {}
        for j in d.get("jobs") or []:
            loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            rows.append({"title": j.get("title") or "", "url": j.get("url") or j.get("shortlink") or "",
                         "location": ("Remote, " + loc) if j.get("telecommuting") else loc,
                         "remote": bool(j.get("telecommuting")), "description": "",
                         "posted": (j.get("published_on") or "")[:10], "pay": "", "_name": d.get("name")})
    return rows


def _norm_name(s: str) -> str:
    s = re.sub(r"(?i)\b(inc|llc|ltd|limited|gmbh|bv|b\.v|corp|corporation|co|technologies|technology|labs?|hq|"
               r"careers|jobs|job board)\b\.?", " ", s or "")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def same_company(a: str, b: str) -> bool:
    x, y = _norm_name(a), _norm_name(b)
    return bool(x and y) and (x == y or (len(min(x, y, key=len)) >= 4 and (x in y or y in x)))


def slugs_for(name: str) -> list[str]:
    base = re.sub(r"(?i)\b(inc|llc|ltd|limited|gmbh|corp|corporation)\b\.?", "", name).strip(" ,.")
    words = re.findall(r"[a-z0-9]+", base.lower())
    cands = ["".join(words), "-".join(words)]
    if len(words) > 1 and words[-1] in ("ai", "labs", "lab", "hq", "io", "app", "technologies", "tech"):
        cands += ["".join(words[:-1]), "-".join(words[:-1])]
    return [c for c in dict.fromkeys(cands) if len(c) > 1]


def find_board(http: httpx.Client, company: str, search_fallback: bool) -> tuple[str, str, list[dict]] | None:
    """The company's own board: its name as a slug on each board API (accepted only when the board's own
    name is the company), else a search for its careers page."""
    for slug in slugs_for(company):
        for ats in ("ashby", "greenhouse", "lever"):
            rows = read_board(http, ats, slug)
            if rows and same_company(board_name(ats, slug) or "", company):
                return ats, slug, rows
    if not search_fallback:
        return None
    try:
        res = web.search(f"{company} careers jobs", 8, only=web.KEYLESS)
    except Exception:  # noqa: BLE001
        return None
    for hit in res.get("results") or []:
        b = board_of(hit.get("url") or "")
        if not b:
            continue
        rows = read_board(http, *b)
        nm = (rows[0].get("_name") if rows and b[0] == "workable" else None) or board_name(*b) or ""
        if rows and same_company(nm, company):
            return b[0], b[1], rows
    return None


# ---------------------------------------------------------------- 3 + 4. keep and label


_STATE_NAMES = re.compile(
    r"(?i)\b(alabama|alaska|arizona|arkansas|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|"
    r"indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|"
    r"montana|nebraska|nevada|new hampshire|new jersey|new mexico|north carolina|north dakota|ohio|oklahoma|"
    r"oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|utah|vermont|virginia|washington|"
    r"west virginia|wisconsin|wyoming|mid-atlantic|pacific northwest|northeast|north central|south ?east|"
    r"midwest|west coast|east coast)\b")


def tags(location: str) -> list[str]:
    out = [name for name, rx in _PLACE_TAGS if rx.search(location or "")]
    if "United States" not in out and (rb._US_STATES.search(location or "") or _STATE_NAMES.search(location or "")):
        out.append("United States")                                         # "Remote - Utah", "Florida-Remote"
    return out


def role_group(title: str) -> str:
    if _AI.search(title):
        return "AI / ML / FDE"
    if _INFRA.search(title):
        return "DevOps / SRE / Platform"
    if re.search(r"(?i)data", title):
        return "Data"
    return "Software (backend / full stack / SDE)"


def judge(row: dict) -> tuple[bool, str]:
    t = row["title"]
    if not row.get("remote"):
        return False, "not remote"
    if not (rb.is_software(t) or _EXTRA_ROLE.search(t)) or not _ENG.search(t) or _NOT_ROLE.search(t):
        return False, "not a software / AI engineering role"
    if not rb.is_fresher(t) or _SENIOR_PLUS.search(t):
        return False, "explicitly senior"
    if rb.blocked_by_clearance(t + ". " + (row.get("description") or "")):
        return False, "clearance / citizenship"
    loc = row.get("location") or ""
    if _HYBRID_TITLE.search(t) or (re.search(r"(?i)\bhybrid\b|on-?site", loc) and not re.search(r"(?i)remote", loc)):
        return False, "hybrid / on-site"
    usd = row.get("_usd_max")
    if usd and usd < 50000:
        return False, "stated pay under $50k"
    return True, ""


def eligibility(location: str, description: str, title: str = "") -> tuple[bool, str]:
    loc = location or ""
    # the title carries fences and openings the location field leaves out: "Backend Engineer - India"
    # on a board whose location says United States; "Engineer (Remote in the US)"
    title_tags = [x for x in tags(title) if x != "Worldwide"]
    if "India" in title_tags:
        return True, "Open to India (India named)"
    t = tags(loc)
    if title_tags and "Worldwide" not in t:
        t = list(dict.fromkeys(title_tags + [x for x in t if x != "Worldwide"]))
    specific = [x for x in t if x != "Worldwide"]
    if "India" in t:
        return True, "Open to India (India named)"
    if "Worldwide" in t or re.search(r"(?i)any location", loc) or norm.remote_from_india(loc, ""):
        if "APAC" in t and "Worldwide" not in t:
            return True, "Open to India? (APAC — confirm India is included)"
        return True, "Open to India (worldwide / anywhere)"
    if not specific and norm.remote_from_india(loc, description):
        return True, "Open to India (the posting says it hires from anywhere)"
    t = specific
    if not t:
        if re.fullmatch(r"(?i)[\s,;()-]*((remote|multiple locations|various|distributed)[\s,;()-]*)*", loc):
            return False, "Remote — country not stated (check the posting)"
        return False, f"Remote — {loc[:60]} only"
    regions = [x for x in t if x in ("Europe", "Americas", "LATAM", "APAC")]
    if regions and len(t) == len(regions):
        return False, f"Remote — {', '.join(regions)} only"
    return False, f"Remote — {', '.join(t)} only (needs local work authorisation or an EOR)"


def to_postings(company: str, ats: str, slug: str, rows: list[dict], via: str, stamp: str,
                stats: dict) -> list[Posting]:
    out = []
    for r in rows:
        ok, why = judge(r)
        if not ok:
            stats[why] = stats.get(why, 0) + 1
            continue
        india, elig = eligibility(r["location"], r.get("description") or "", r["title"])
        out.append(Posting(
            company=company, title=r["title"].strip(), url=r["url"], location=r["location"] or "Remote",
            remote_from_india=india, eligibility=elig, countries=", ".join(tags(r["location"])) or "—",
            role_group=role_group(r["title"]), pay=r.get("pay") or "", posted=r.get("posted") or "",
            board=ats, board_url={"greenhouse": f"https://job-boards.greenhouse.io/{slug}",
                                  "lever": f"https://jobs.lever.co/{slug}", "ashby": f"https://jobs.ashbyhq.com/{slug}",
                                  "workable": f"https://apply.workable.com/{slug}"}[ats],
            found_via=via, verified_open_at=stamp))
    return out


# ---------------------------------------------------------------- 5. run


def run(target: int, per_company: int, workers: int, search_fallback_max: int) -> dict:
    t0 = time.time()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    if not reach.available():
        raise SystemExit("agent-reach is not installed or is switched off (research.agent_reach.enabled)")
    # a batch run rests a rate-limited channel for 2 minutes, not the scheduler's hour, and retries
    reach.RATE_LIMIT_COOLDOWN_S = 120.0
    reach.COOLDOWN_S = 90.0

    with ThreadPoolExecutor(max_workers=2) as pool:            # the two discovery channels, side by side
        f_li = pool.submit(discover_linkedin, 2)
        f_bd = pool.submit(discover_boards, 2)
        li, boards = f_li.result(), f_bd.result()

    stats: dict[str, int] = {}
    postings: list[Posting] = []
    seen_boards: set[tuple[str, str]] = set()
    http = httpx.Client(headers=UA, timeout=20, follow_redirects=True)

    # boards the search found directly
    def from_board(key):
        ats, slug = key
        rows = read_board(http, ats, slug)
        if not rows:
            return key, None, []
        name = (rows[0].get("_name") if ats == "workable" else None) or board_name(ats, slug)
        return key, name, rows

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(from_board, k) for k in boards]):
            key, name, rows = f.result()
            if not name or GIG.search(name) or _NOT_EMPLOYER.search(name):
                continue
            seen_boards.add(key)
            postings += to_postings(name, key[0], key[1], rows, f"agent-reach + web search ({boards[key]})",
                                    stamp, stats)
    log.info("board pass: %d postings from %d boards", len(postings), len(seen_boards))

    # LinkedIn companies: find their own board, then prove the listing there
    have = {_norm_name(p.company) for p in postings}
    todo = [c for c in li if _norm_name(c) not in have]
    fallback_left = [search_fallback_max]
    proved_li = {"found": 0, "missing": 0}

    def from_linkedin(company):
        use_search = fallback_left[0] > 0
        if use_search:
            fallback_left[0] -= 1
        return company, find_board(http, company, use_search)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, f in enumerate(as_completed([pool.submit(from_linkedin, c) for c in todo]), 1):
            company, found = f.result()
            if not found:
                proved_li["missing"] += 1
                continue
            ats, slug, rows = found
            if (ats, slug.lower()) in seen_boards:
                continue
            seen_boards.add((ats, slug.lower()))
            proved_li["found"] += 1
            postings += to_postings(company, ats, slug, rows, "agent-reach linkedin (public) -> company board",
                                    stamp, stats)
            if i % 50 == 0:
                log.info("linkedin companies: %d/%d, %d postings", i, len(todo), len(postings))
    http.close()

    # dedup, rank, cap per company
    uniq: dict[str, Posting] = {}
    for p in postings:
        uniq.setdefault(norm.fingerprint(p.company, p.title) + "|" + p.location.lower(), p)
    group_rank = {"AI / ML / FDE": 0, "Software (backend / full stack / SDE)": 1, "DevOps / SRE / Platform": 2, "Data": 3}
    ranked = list(uniq.values())
    ranked.sort(key=lambda p: p.posted or "", reverse=True)            # newest first …
    ranked.sort(key=lambda p: group_rank.get(p.role_group, 9))       # … within role group …
    ranked.sort(key=lambda p: not p.remote_from_india)               # … open-to-India first (stable sorts)
    per: dict[str, int] = {}
    final: list[Posting] = []
    for p in ranked:
        k = _norm_name(p.company)
        if per.get(k, 0) >= per_company:
            continue
        per[k] = per.get(k, 0) + 1
        final.append(p)
        if len(final) >= target:
            break

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    cols = ["company", "title", "role_group", "eligibility", "remote_from_india", "location", "countries", "pay",
            "posted", "url", "board", "board_url", "verified_open_at", "found_via"]
    csv_path = OUT_DIR / f"remote_intl_{day}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for p in final:
            w.writerow(asdict(p))
    summary = {
        "written": len(final), "target": target, "csv": str(csv_path),
        "open_to_india": sum(p.remote_from_india for p in final),
        "companies": len({_norm_name(p.company) for p in final}),
        "by_role": {g: sum(p.role_group == g for p in final) for g in group_rank},
        "by_eligibility": dict(sorted(((e, sum(p.eligibility == e for p in final)) for e in {p.eligibility for p in final}),
                                      key=lambda kv: -kv[1])),
        "proved_open_before_cap": len(uniq),
        "linkedin_companies": len(li), "linkedin_companies_board_found": proved_li["found"],
        "linkedin_companies_no_board": proved_li["missing"],
        "boards_from_search": len(boards), "boards_read": len(seen_boards),
        "dropped": dict(sorted(stats.items(), key=lambda kv: -kv[1])),
        "minutes": round((time.time() - t0) / 60, 1),
    }
    (OUT_DIR / f"remote_intl_{day}.json").write_text(
        json.dumps({"summary": summary, "postings": [asdict(p) for p in final],
                    "all_proved_open": [asdict(p) for p in ranked]}, indent=1, ensure_ascii=False),
        encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", type=int, default=500)
    ap.add_argument("--per-company", type=int, default=6)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--search-fallback", type=int, default=150,
                    help="LinkedIn companies whose board is looked for by web search when the name-as-slug fails")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(json.dumps(run(a.target, a.per_company, a.workers, a.search_fallback), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
