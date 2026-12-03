"""Globally remote roles — open to anyone, anywhere — asking for at most ~3 years of experience.

2026-12-03, Tejmul: "i want company for remote globally, and consider all country each and every country
where they are giving remote to global and 3 years experience in role, i need not only india, but whole
international". So this keeps a posting only when the POSTING ITSELF opens it to the whole world
(worldwide / anywhere / global / any location) — "Remote – US" or "Remote – EMEA" is not global — from a
company in any country, and only when it asks for 0–3 years (or states no number).

SOURCES (run side by side)
    company boards   every Greenhouse / Lever / Ashby / Workable board the Agent Reach + keyless search finds
                     (yesterday's discovery, cached, plus searches phrased for worldwide roles), read live
    himalayas        the public API with worldwide=true — postings with no country restriction at all
    we work remotely the RSS feeds; region "Anywhere in the World"
    remotive         the public API; candidate_required_location Worldwide / Anywhere
    remoteok         the public API; location Worldwide / Anywhere

OPEN — a board posting is open because the company's own board lists it right now. A job-board posting is
open because the board's live feed lists it today; when its apply link is a company ATS board, that board is
read too and the posting must still be there (verified_on_company_board = yes), else it is dropped.

KEEP — remote_intl_hunt.judge (software / AI engineering title, not senior / staff / lead, no clearance, not
hybrid, pay >= $50k/yr where stated), full-time where the source says, not an agency or gig marketplace, and
experience asked <= 3 years (read from the description: the highest "N+ years" requirement; none stated = kept).

    uv run python scripts/global_remote_hunt.py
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
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import remote_intl_hunt as h  # noqa: E402
from jobhunter import normalize as norm  # noqa: E402
from jobhunter.india_boards import board_name  # noqa: E402
from jobhunter.research import reach, web  # noqa: E402
from jobhunter.scrapers.base import html_to_text  # noqa: E402

log = logging.getLogger("global_remote")
UA = {"User-Agent": "Mozilla/5.0 (compatible; jobhunter/1.0; +public job boards)"}
OUT_DIR = ROOT / "data" / "remote_intl"
MAX_YEARS = 3

ROLES = h.ROLES + ["frontend engineer", "mobile engineer", "cloud engineer", "python developer",
                   "react developer", "golang engineer", "typescript engineer"]

# ---------------------------------------------------------------- global + experience

_GLOBAL = re.compile(r"(?i)\b(worldwide|anywhere|global(?:ly)?|any location|international|all countries|"
                     r"work from anywhere|remote\s*-?\s*world)\b")
_FENCE = re.compile(r"(?i)\b(only|based in|must be (?:located|based)|residents? of)\b")


MODE = "global"          # "india": also India-remote and APAC-with-India roles (--india)


def eligible(location: str, description: str = "", title: str = "") -> bool:
    """global: open to the whole world. india: open to someone working from India — the world, India
    named (\"Remote - India\"), or APAC (remote_intl_hunt.eligibility, which reads the title too)."""
    if is_global(location):
        return True
    return MODE == "india" and h.eligibility(location, description, title)[0]


def is_global(location: str) -> bool:
    """The posting's own location opens it to the world, and does not fence it in the same breath."""
    loc = location or ""
    return bool(_GLOBAL.search(loc)) and not re.search(r"(?i)(us|usa|uk|eu|europe|canada|americas?) only", loc)


_YEARS = [
    # "3+ years", "2-4 years", "3 to 5 yrs" ... followed by experience-ish words
    re.compile(r"(?i)\b(\d{1,2})\s*(?:\+|plus)?\s*(?:-|–|—|to)?\s*(?:\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b"
               r"[^.\n]{0,70}?\b(experience|exp\b|professional|industry|hands-on|working|building|shipping|with|of|"
               r"in (?:software|backend|frontend|full[- ]?stack|engineering|devops|production|a))"),
    # "at least 4 years", "minimum of 5 years", "min. 3 yrs"
    re.compile(r"(?i)\b(?:at least|minimum(?: of)?|min\.?|over|more than)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b()"),
    # "experience: 5+ years", "5+ YOE"
    re.compile(r"(?i)\b(\d{1,2})\s*\+?\s*(?:yoe)\b()"),
]


def years_asked(text: str | None) -> int | None:
    """The highest minimum-years requirement the posting states, or None when it states none."""
    t = text or ""
    found = []
    for rx in _YEARS:
        for m in rx.finditer(t):
            n = int(m.group(1))
            if 0 < n <= 15:
                found.append(n)
    return max(found) if found else None


# ---------------------------------------------------------------- posting record


@dataclass
class G:
    company: str
    title: str
    role_group: str
    experience_asked: str
    location: str
    employment: str
    pay: str
    posted: str
    url: str
    source: str
    verified_on_company_board: str
    company_board: str
    checked_at: str


def keep(company: str, title: str, location: str, description: str, pay_usd_max=None,
         employment: str = "", stats: dict | None = None) -> tuple[bool, str, int | None]:
    st = stats if stats is not None else {}

    def no(why):
        st[why] = st.get(why, 0) + 1
        return False, why, None

    if not company or h.GIG.search(company) or h._NOT_EMPLOYER.search(company):
        return no("agency / gig marketplace")
    ok, why = h.judge({"title": title, "remote": True, "location": location, "description": description,
                       "_usd_max": pay_usd_max})
    if not ok:
        return no(why)
    if re.search(r"(?i)\brobotic", title):
        return no("not software (robotics)")
    if re.search(r"(?i)\b(?:sde|engineer|developer)\s*-?\s*(?:3|4|5)\b", title):
        return no("explicitly senior")                                   # "Software Development Engineer 3-1"
    if re.search(r"(?i)\boffshore\b|\|\s*client\b", title):
        return no("agency / gig marketplace")                           # "Backend Developer | Offshore | <client>"
    if [x for x in h.tags(title) if x not in ({"Worldwide", "India", "APAC"} if MODE == "india" else {"Worldwide"})]:            # "Intern 2027 (USA)", "Engineer - LATAM"
        return no("title names one country or region")
    if employment and re.search(r"(?i)part|contract|freelanc|intern|temporary", employment) \
            and not re.search(r"(?i)full", employment):
        return no("not full-time")
    yrs = years_asked(description)
    if yrs is not None and yrs > MAX_YEARS:
        return no(f"asks more than {MAX_YEARS} years")
    return True, "", yrs


def exp_label(yrs: int | None) -> str:
    return f"{yrs}+ years" if yrs else "not stated"


# ---------------------------------------------------------------- sources


def from_himalayas(http: httpx.Client, stamp: str, st: dict) -> list[G]:
    out, seen = [], set()
    # global mode: no country restriction at all; india mode: every posting a person in India may take
    # (worldwide, or a list of countries that includes India) — Himalayas' own country filter
    feed = {"worldwide": "true"} if MODE == "global" else {"country": "India"}
    for q in ROLES:
        for page in range(1, 16):
            try:
                d = http.get("https://himalayas.app/jobs/api/search", params={"q": q, "page": page, **feed}).json()
            except Exception:  # noqa: BLE001
                break
            js = d.get("jobs") or []
            for j in js:
                url = j.get("applicationLink") or j.get("guid")
                where = [str(x) for x in (j.get("locationRestrictions") or [])]
                if not url or url in seen or (MODE == "global" and where):
                    continue
                seen.add(url)
                loc = "Remote — " + (", ".join(where) if where else "Worldwide")
                desc = html_to_text(j.get("description") or j.get("excerpt") or "", limit=8000)
                lo, hi, cur = j.get("minSalary"), j.get("maxSalary"), (j.get("currency") or "USD")
                usd = hi if (cur or "USD").upper() == "USD" and (j.get("salaryPeriod") or "annual") == "annual" else None
                ok, _, yrs = keep(j.get("companyName") or "", j.get("title") or "", loc, desc,
                                  usd, j.get("employmentType") or "", st)
                if ok:
                    out.append(G(j.get("companyName").strip(), j["title"].strip(), h.role_group(j["title"]),
                                 exp_label(yrs), loc, j.get("employmentType") or "",
                                 f"{cur} {lo or ''}-{hi or ''}".strip() if (lo or hi) else "",
                                 (j.get("pubDate") and datetime.fromtimestamp(int(j["pubDate"]), timezone.utc)
                                  .strftime("%Y-%m-%d")) if str(j.get("pubDate") or "").isdigit() else "",
                                 url, "himalayas", "", "", stamp))
            if len(js) < 20:
                break
            time.sleep(0.4)
    log.info("himalayas: %d kept", len(out))
    return out


_WWR_FEEDS = ["remote-jobs", "categories/remote-back-end-programming-jobs", "categories/remote-front-end-programming-jobs",
              "categories/remote-full-stack-programming-jobs", "categories/remote-devops-sysadmin-jobs",
              "categories/remote-programming-jobs"]


def from_wwr(http: httpx.Client, stamp: str, st: dict) -> list[G]:
    import feedparser
    out, seen = [], set()
    for f in _WWR_FEEDS:
        try:
            text = http.get(f"https://weworkremotely.com/{f}.rss").text
        except Exception:  # noqa: BLE001
            continue
        regions = re.findall(r"<item>.*?<region>(.*?)</region>.*?<link>(.*?)</link>", text, re.S)
        region_of = {link.strip(): reg for reg, link in regions}
        for e in feedparser.parse(text).entries:
            link = (e.get("link") or "").strip()
            reg = region_of.get(link) or e.get("region") or ""
            if link in seen or not re.search(r"(?i)anywhere in the world|worldwide", reg):
                continue
            seen.add(link)
            company, _, title = (e.get("title") or "").partition(":")
            if not title:
                continue
            desc = html_to_text(e.get("summary") or e.get("description") or "", limit=8000)
            ok, _, yrs = keep(company.strip(), title.strip(), "Remote — Anywhere in the World", desc, None,
                              e.get("type") or "", st)
            if ok:
                out.append(G(company.strip(), title.strip(), h.role_group(title), exp_label(yrs),
                             "Remote — Anywhere in the World", e.get("type") or "", "",
                             time.strftime("%Y-%m-%d", e.published_parsed) if e.get("published_parsed") else "",
                             link, "weworkremotely", "", "", stamp))
    log.info("wwr: %d kept", len(out))
    return out


def from_remotive(http: httpx.Client, stamp: str, st: dict) -> list[G]:
    out, seen = [], set()
    batches = []
    for params in ({"category": "software-dev"}, {"category": "devops"}, {"category": "data"},
                   {"category": "ai-ml"}, {"search": "engineer"}, {"search": "developer"}, {"search": "AI"}):
        try:
            batches += http.get("https://remotive.com/api/remote-jobs", params=params).json().get("jobs") or []
        except Exception:  # noqa: BLE001
            continue
    for j in batches:
        url = j.get("url")
        loc = j.get("candidate_required_location") or ""
        if not url or url in seen or not re.fullmatch(r"(?i)\s*(worldwide|anywhere|global)\s*", loc):
            continue
        seen.add(url)
        desc = html_to_text(j.get("description") or "", limit=8000)
        ok, _, yrs = keep(j.get("company_name") or "", j.get("title") or "", "Remote — Worldwide", desc, None,
                          j.get("job_type") or "", st)
        if ok:
            out.append(G(j["company_name"].strip(), j["title"].strip(), h.role_group(j["title"]), exp_label(yrs),
                         "Remote — Worldwide", j.get("job_type") or "", j.get("salary") or "",
                         (j.get("publication_date") or "")[:10], url, "remotive", "", "", stamp))
    log.info("remotive: %d kept", len(out))
    return out


def from_remoteok(http: httpx.Client, stamp: str, st: dict) -> list[G]:
    out = []
    try:
        rows = http.get("https://remoteok.com/api").json()[1:]
    except Exception:  # noqa: BLE001
        return out
    for j in rows:
        loc = (j.get("location") or "").strip()
        if not re.search(r"(?i)worldwide|anywhere|global", loc):
            continue
        desc = html_to_text(j.get("description") or "", limit=8000)
        usd = j.get("salary_max") or None
        ok, _, yrs = keep(j.get("company") or "", j.get("position") or "", "Remote — Worldwide", desc, usd, "", st)
        if ok:
            pay = f"USD {j.get('salary_min')}-{j.get('salary_max')}" if j.get("salary_max") else ""
            out.append(G(j["company"].strip(), j["position"].strip(), h.role_group(j["position"]), exp_label(yrs),
                         f"Remote — {loc}", "", pay, (j.get("date") or "")[:10], j.get("url") or j.get("apply_url"),
                         "remoteok", "", "", stamp))
    log.info("remoteok: %d kept", len(out))
    return out


#: company (normalised) -> {title key: location on the company's own board}, filled while boards are read
BOARD_INDEX: dict[str, dict[str, str]] = {}


def _tkey(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


def cross_check(g: G) -> str:
    """For a job-board posting whose company board was read in this run: 'global', 'fenced' (the company
    lists it for one country/region), 'gone' (the company no longer lists it), or 'unknown'."""
    board = BOARD_INDEX.get(h._norm_name(g.company))
    if not board:
        return "unknown"
    loc = board.get(_tkey(g.title))
    if loc is None:
        return "gone"
    return "global" if eligible(loc, "", g.title) else "fenced"


def from_boards(http: httpx.Client, stamp: str, st: dict, workers: int) -> list[G]:
    """Company boards: yesterday's Agent Reach + keyless discovery (cached) and searches phrased for
    worldwide roles; every board read live and only worldwide postings kept."""
    boards = h.discover_boards(2)
    extra_q = [f"site:{host} {r} remote {p}" for r in ("software engineer", "backend engineer", "full stack engineer",
                                                         "AI engineer", "machine learning engineer", "devops engineer",
                                                         "forward deployed engineer", "product engineer")
               for host in h.HOSTS.values() for p in (("anywhere in the world", "work from anywhere", "global") if MODE == "global"
                                     else ("India", "anywhere in the world", "APAC", "global"))]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for res in pool.map(lambda q: web.search(q, 10, only=web.KEYLESS), extra_q):
            for hit in res.get("results") or []:
                b = h.board_of(hit.get("url") or "")
                if b:
                    boards.setdefault((b[0], b[1].lower()), "worldwide search")
    log.info("boards to read: %d", len(boards))

    def one(key):
        ats, slug = key
        rows = h.read_board(http, ats, slug)
        if not rows:
            return []
        name = (rows[0].get("_name") if ats == "workable" else None) or board_name(ats, slug)
        if not name:
            return []
        # every posting on the board, global or not: the cross-check for job-board reposts
        co = h._norm_name(name)
        BOARD_INDEX.setdefault(co, {})
        for r in rows:
            BOARD_INDEX[co][_tkey(r["title"])] = r.get("location") or ""
        out = []
        for r in rows:
            if not r.get("remote") or not eligible(r.get("location") or "", r.get("description") or "", r["title"]):
                continue
            ok, _, yrs = keep(name, r["title"], r["location"], r.get("description") or "", r.get("_usd_max"), "", st)
            if ok:
                out.append(G(name, r["title"].strip(), h.role_group(r["title"]), exp_label(yrs), r["location"],
                             "", r.get("pay") or "", r.get("posted") or "", r["url"], f"company board ({ats})",
                             "yes", f"https://{h.HOSTS.get(ats, ats)}/{slug}", stamp))
        return out

    out: list[G] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(one, k) for k in boards]):
            out += f.result()
    log.info("company boards: %d kept", len(out))
    return out


# ---------------------------------------------------------------- verify job-board postings on the company board


def verify_on_board(http: httpx.Client, g: G, cache: dict) -> G | None:
    """When a job-board posting's apply link is a company ATS board, the posting must still be on it."""
    try:
        page = http.get(g.url, timeout=20)
        final = str(page.url)
        text = page.text[:200000]
    except Exception:  # noqa: BLE001
        return g
    b = h.board_of(final) or next((h.board_of(m) for m in re.findall(r"https?://[^\"' <>]+", text)
                                   if h.board_of(m)), None)
    if not b:
        return g
    key = (b[0], b[1].lower())
    if key not in cache:
        cache[key] = h.read_board(http, *b)
    rows = cache[key]
    if not rows:
        return g
    want = re.sub(r"[^a-z0-9]", "", g.title.lower())
    match = [r for r in rows if re.sub(r"[^a-z0-9]", "", (r["title"] or "").lower()) == want]
    if not match:
        return None      # the company's own board no longer lists it
    # the company's own location wins over the job board's label (2026-12-03: WWR called GitLab's
    # UK-remote role and Pinterest's "(USA)" internship "Anywhere in the World")
    globl = [r for r in match if eligible(r.get("location") or "", r.get("description") or "", r["title"])]
    if not globl:
        return None
    g.location = globl[0].get("location") or g.location
    g.verified_on_company_board = "yes"
    g.company_board = f"https://{h.HOSTS.get(b[0], b[0])}/{b[1]}"
    return g


# ---------------------------------------------------------------- run


def run(per_company: int, workers: int) -> dict:
    t0 = time.time()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    st: dict[str, int] = {}
    http = httpx.Client(headers=UA, timeout=30, follow_redirects=True)
    reach.RATE_LIMIT_COOLDOWN_S, reach.COOLDOWN_S = 120.0, 90.0

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = [pool.submit(from_himalayas, http, stamp, st), pool.submit(from_wwr, http, stamp, st),
                pool.submit(from_remotive, http, stamp, st), pool.submit(from_remoteok, http, stamp, st),
                pool.submit(from_boards, http, stamp, st, workers)]
        found = [g for f in futs for g in f.result()]
    per_source = {}
    for g in found:
        k = g.source.split(" (")[0]
        per_source[k] = per_source.get(k, 0) + 1

    # job-board postings: confirm on the company's own board where the apply link leads to one
    cache: dict = {}
    jobboard = [g for g in found if g.verified_on_company_board != "yes"]
    gone = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        checked = list(pool.map(lambda g: verify_on_board(http, g, cache), jobboard))
    gone = sum(1 for c in checked if c is None)
    checked = [c for c in checked if c]
    # job-board reposts of companies whose own board we read: the company's word wins (2026-12-03: WWR
    # labelled GitLab's UK-remote Workflow Engine role "Anywhere in the World")
    fenced = 0
    kept_checked = []
    for c in checked:
        if c.verified_on_company_board == "yes":
            kept_checked.append(c)
            continue
        verdict = cross_check(c)
        if verdict in ("fenced", "gone"):
            fenced += verdict == "fenced"
            gone += verdict == "gone"
            continue
        if verdict == "global":
            c.verified_on_company_board = "yes"
        kept_checked.append(c)
    final_pool = [g for g in found if g.verified_on_company_board == "yes"] + kept_checked
    for g in final_pool:
        if not g.verified_on_company_board:
            g.verified_on_company_board = "no (listed on the job board's live feed today)"
    http.close()

    # dedup (company + title), prefer the company-board copy; rank; cap per company
    best: dict[str, G] = {}
    for g in final_pool:
        k = norm.fingerprint(g.company, g.title)
        if k not in best or (g.verified_on_company_board == "yes" and best[k].verified_on_company_board != "yes"):
            best[k] = g
    group_rank = {"AI / ML / FDE": 0, "Software (backend / full stack / SDE)": 1, "DevOps / SRE / Platform": 2, "Data": 3}
    ranked = sorted(best.values(), key=lambda g: g.posted or "", reverse=True)
    ranked.sort(key=lambda g: group_rank.get(g.role_group, 9))
    ranked.sort(key=lambda g: g.verified_on_company_board != "yes")
    per: dict[str, int] = {}
    final: list[G] = []
    for g in ranked:
        k = h._norm_name(g.company)
        if per.get(k, 0) >= per_company:
            continue
        per[k] = per.get(k, 0) + 1
        final.append(g)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    path = OUT_DIR / f"{MODE}_remote_{day}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(G.__dataclass_fields__))
        w.writeheader()
        for g in final:
            w.writerow(asdict(g))
    summary = {
        "written": len(final), "csv": str(path), "companies": len(per),
        "found_per_source": per_source,
        "dropped_not_on_company_board_any_more": gone,
        "dropped_company_board_says_country_only": fenced,
        "verified_on_company_board": sum(g.verified_on_company_board == "yes" for g in final),
        "experience": {"0-3 years stated": sum(g.experience_asked != "not stated" for g in final),
                       "not stated": sum(g.experience_asked == "not stated" for g in final)},
        "by_role": {k: sum(g.role_group == k for g in final) for k in group_rank},
        "dropped": dict(sorted(st.items(), key=lambda kv: -kv[1])[:12]),
        "minutes": round((time.time() - t0) / 60, 1),
    }
    (OUT_DIR / f"{MODE}_remote_{day}.json").write_text(
        json.dumps({"summary": summary, "postings": [asdict(g) for g in final]}, indent=1, ensure_ascii=False),
        encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--per-company", type=int, default=6)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--india", action="store_true",
                    help="also roles open to India specifically (Remote - India, APAC), not only worldwide")
    a = ap.parse_args()
    global MODE
    MODE = "india" if a.india else "global"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(json.dumps(run(a.per_company, a.workers), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
