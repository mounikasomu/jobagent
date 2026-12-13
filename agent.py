"""Job agent: fetch -> hard filters -> score (Claude) -> penalties -> tailor -> (optionally) apply -> log -> notify.
Run:  python agent.py
Env:  GEMINI_API_KEY (provider: gemini) or ANTHROPIC_API_KEY (provider: anthropic);
      TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID (optional)
"""
import csv, datetime as dt, html, json, os, re, sys, time
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).parent
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
PROFILE = yaml.safe_load((ROOT / "profile.yaml").read_text())
RESUME = (ROOT / "resume.txt").read_text()
LOG = ROOT / "data" / "applied.csv"
FIELDS = ["date", "source", "company", "title", "location", "employment", "salary_lpa", "url",
          "score", "status", "notes"]
UA = {"User-Agent": "Mozilla/5.0 (personal job agent)"}
PERIOD = {"year": 1, "annual": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}
PROVIDER = CFG.get("provider", "gemini")


# ---------- helpers ----------
def strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def get_json(url, **kw):
    try:
        r = requests.get(url, headers=UA, timeout=30, **kw)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"[warn] {url}: {e}")
        return None


def seen_urls():
    if not LOG.exists():
        return set()
    with LOG.open() as f:
        return {row["url"] for row in csv.DictReader(f)}


def log_row(row):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    with LOG.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in FIELDS})


def notify(text):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        print(text)
        return
    requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                  data={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}, timeout=30)


# ---------- currency ----------
def fx_rates():
    data = get_json("https://open.er-api.com/v6/latest/USD")
    rates = (data or {}).get("rates")
    if rates and "INR" in rates:
        return rates
    print("[warn] live FX failed, using fallback USD/INR")
    return {"USD": 1.0, "INR": float(CFG["fallback_usd_inr"])}


def to_inr(amount, cur, rates):
    cur = (cur or "").upper()
    if cur == "INR":
        return amount
    if cur in rates and "INR" in rates:
        return amount / rates[cur] * rates["INR"]
    return None


def salary_check(s, rates):
    """Returns (status, lpa): status in ok | below | unknown."""
    try:
        if not s.get("salary_found"):
            return "unknown", None
        mult = PERIOD.get(str(s.get("salary_period") or "year").lower(), 1)
        vals = []
        for k in ("salary_min", "salary_max"):
            if s.get(k):
                v = to_inr(float(s[k]) * mult, s.get("salary_currency"), rates)
                if v:
                    vals.append(v)
        if not vals:
            return "unknown", None
        ref = max(vals) if CFG["salary_compare"] == "max" else min(vals)
        lpa = round(ref / 100000, 1)
        return ("ok" if lpa >= CFG["min_ctc_lpa"] else "below"), lpa
    except Exception:
        return "unknown", None


# ---------- sources ----------
def norm_emp(x):
    x = re.sub(r"[^a-z]", "", (x or "").lower())
    if x in ("fulltime", "full"):
        return "full_time"
    if not x:
        return "unknown"
    return x  # parttime, contract, internship, freelance ...


def from_remotive():
    out = []
    for cat in CFG.get("remotive_categories", ["product", "project-management"]):
        data = get_json("https://remotive.com/api/remote-jobs", params={"category": cat, "limit": 200})
        for j in (data or {}).get("jobs", []):
            sal = j.get("salary") or ""
            out.append(dict(source="remotive", company=j["company_name"], title=j["title"],
                            location=j.get("candidate_required_location", "") + " (remote)",
                            employment=norm_emp(j.get("job_type")), url=j["url"],
                            description=(f"Listed salary: {sal}. " if sal else "") + strip_html(j.get("description", ""))))
    return out


def from_remoteok():
    data = get_json("https://remoteok.com/api")
    out = []
    for j in (data or []):
        if not isinstance(j, dict) or not j.get("position"):
            continue
        sal = f"Listed salary: {j['salary_min']}-{j['salary_max']} USD per year. " if j.get("salary_min") else ""
        out.append(dict(source="remoteok", company=j.get("company", ""), title=j["position"],
                        location=(j.get("location") or "Worldwide") + " (remote)", employment="unknown",
                        url=j.get("url") or j.get("apply_url", ""), description=sal + strip_html(j.get("description", ""))))
    return out


def from_wwr(feed):
    import xml.etree.ElementTree as ET
    try:
        r = requests.get(feed, headers=UA, timeout=30)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"[warn] {feed}: {e}")
        return []
    out = []
    for it in root.iter("item"):
        t = (it.findtext("title") or "").strip()
        company, _, title = t.partition(": ")
        region = it.findtext("region") or "Anywhere"
        out.append(dict(source="wwr", company=company if title else "", title=title or t,
                        location=f"{region} (remote)", employment="unknown", url=(it.findtext("link") or "").strip(),
                        description=strip_html(it.findtext("description") or "")))
    return out


def from_greenhouse(token):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    return [dict(source="greenhouse", company=token, title=j["title"],
                 location=(j.get("location") or {}).get("name", ""), employment="unknown",
                 url=j["absolute_url"], description=strip_html(j.get("content", ""))) for j in (data or {}).get("jobs", [])]


def from_lever(name):
    data = get_json(f"https://api.lever.co/v0/postings/{name}", params={"mode": "json"})
    out = []
    for j in (data or []):
        c = j.get("categories") or {}
        sal = j.get("salaryRange")
        desc = (f"Listed salary: {sal}. " if sal else "") + (j.get("descriptionPlain") or "")
        out.append(dict(source="lever", company=name, title=j["text"], location=c.get("location", "") or "",
                        employment=norm_emp(c.get("commitment")), url=j["hostedUrl"], description=desc))
    return out


def from_ashby(name):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{name}", params={"includeCompensation": "true"})
    out = []
    for j in (data or {}).get("jobs", []):
        comp = (j.get("compensation") or {}).get("compensationTierSummary", "")
        desc = (f"Listed salary: {comp}. " if comp else "") + (j.get("descriptionPlain") or "")
        loc = j.get("location", "") + (" (remote)" if j.get("isRemote") else "")
        out.append(dict(source="ashby", company=name, title=j["title"], location=loc,
                        employment=norm_emp(j.get("employmentType")), url=j["jobUrl"], description=desc))
    return out


def fetch_all():
    jobs, counts = [], {}

    def add(name, items):
        counts[name] = len(items)
        jobs.extend(items)

    if CFG.get("use_remotive"): add("remotive", from_remotive())
    if CFG.get("use_remoteok"): add("remoteok", from_remoteok())
    for f in CFG.get("wwr_feeds", []): add("wwr", from_wwr(f))
    for t in CFG.get("greenhouse", []): add(f"greenhouse:{t}", from_greenhouse(t))
    for t in CFG.get("lever", []): add(f"lever:{t}", from_lever(t))
    for t in CFG.get("ashby", []): add(f"ashby:{t}", from_ashby(t))
    print("Fetched per source:", counts)
    uniq = {}
    for j in jobs:
        if j["url"]:
            uniq.setdefault(j["url"], j)
    return list(uniq.values())


ONSITE = re.compile(r"hybrid|on[- ]?site|in[- ]office|office[- ]based", re.I)


def hard_reject_reason(j):
    """Cheap code-level checks before spending any AI calls."""
    if CFG["full_time_only"] and j["employment"] not in ("full_time", "unknown"):
        return f"rejected: {j['employment']}"
    if CFG["remote_only"]:
        if ONSITE.search(j["location"]):
            return "rejected: hybrid/on-site"
        blob = (j["location"] + " " + j["title"] + " " + j["description"][:2000]).lower()
        if j["source"] != "remotive" and "remote" not in blob:
            return "rejected: no remote signal"
    return None


def prefilter(jobs):
    inc, exc = re.compile(CFG["title_include_regex"], re.I), re.compile(CFG["title_exclude_regex"], re.I)
    block = [b.lower() for b in CFG.get("company_blocklist", [])]
    done = seen_urls()
    st = dict(fetched=len(jobs), already_seen=0, title_no_match=0, blocked_company=0, hard_rejected=0)
    keep = []
    for j in jobs:
        if j["url"] in done:
            st["already_seen"] += 1; continue
        if not inc.search(j["title"]) or exc.search(j["title"]):
            st["title_no_match"] += 1; continue
        if any(b in j["company"].lower() for b in block):
            st["blocked_company"] += 1; continue
        reason = hard_reject_reason(j)
        if reason:
            st["hard_rejected"] += 1
            log_row(dict(date=dt.date.today().isoformat(), source=j["source"], company=j["company"],
                         title=j["title"], location=j["location"], employment=j["employment"],
                         url=j["url"], score=-100, status=reason))
            continue
        keep.append(j)
    print("Filter stages:", st, "-> passing to AI:", len(keep))
    return keep[: CFG["max_jobs_scored_per_run"]], st


# ---------- Claude ----------
def _call_gemini(prompt, max_tokens):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{CFG['model']}:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_tokens,
                                 "temperature": 0.2}}
    headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"}
    for attempt in range(5):
        time.sleep(CFG.get("request_delay_seconds", 5))          # stay under free-tier rate limits
        r = requests.post(url, headers=headers, json=body, timeout=90)
        if r.status_code in (429, 500, 503):                      # rate limit / overloaded: back off and retry
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        parts = (((r.json().get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts)
    return ""


def _call_anthropic(prompt, max_tokens):
    from anthropic import Anthropic            # pip install anthropic (only needed for this provider)
    msg = Anthropic().messages.create(model=CFG["model"], max_tokens=max_tokens,
                                      messages=[{"role": "user", "content": prompt}])
    return "".join(b.text for b in msg.content if b.type == "text")


def ask_json(prompt, max_tokens=1500):
    try:
        text = _call_gemini(prompt, max_tokens) if PROVIDER == "gemini" else _call_anthropic(prompt, max_tokens)
    except Exception as e:
        print(f"[warn] model call failed: {e}")
        return {}
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except Exception:
        return {}


def score(job):
    p = f"""You are screening jobs for a candidate. Be strict and honest. Read the whole posting for hidden requirements.
CANDIDATE RESUME:\n{RESUME}\n
CANDIDATE: based in India. Wants ONLY fully remote, FULL-TIME roles she can legally do from India. Not hybrid, not on-site, no internships/part-time/contract.
Target roles: Associate/Junior/Senior Product Manager, Technical Product Manager, Product Owner, Product Analyst, Technical Project Manager, Program Manager, Junior Program Manager, Technical Program Manager. ~6 years total experience (about 2 as PM).
JOB: {job['title']} at {job['company']}\nLocation: {job['location']}\nEmployment type on listing: {job['employment']}\nDescription: {job['description'][:6000]}

Return ONLY JSON:
{{"match_score": 0-100 (fit of skills/seniority only),
 "fully_remote": true/false (false if hybrid, on-site, or occasional office required),
 "remote_ok_from_india": true/false (false if restricted to other countries/regions),
 "employment_type": "full_time|part_time|contract|internship|unknown",
 "company_country": "india|us|other|unknown",
 "salary_found": true/false (only if a salary is explicitly stated),
 "salary_min": number or null, "salary_max": number or null,
 "salary_currency": "INR|USD|EUR|GBP|..." or null,
 "salary_period": "year|month|week|day|hour",
 "seniority_fit": "too junior|good|too senior",
 "red_flags": [], "reason": "one sentence"}}
For Indian salaries given in LPA, convert to full rupees (15 LPA = 1500000, period year). Never guess a salary that is not in the text."""
    return ask_json(p, 800)


def tailor(job):
    p = f"""Write application materials for this job using ONLY facts in the resume. Never invent employers, skills, tools or numbers.
RESUME:\n{RESUME}\nJOB: {job['title']} at {job['company']}\n{job['description'][:5000]}

Return ONLY JSON: {{"cover_letter": "150-200 words, specific, no clichés, first person", "tailored_summary": "2-3 sentence resume summary mirroring the job's keywords", "bullets_to_emphasize": ["3-5 existing resume bullets to move to the top"]}}"""
    return ask_json(p, 1500)


def evaluate(job, s, rates):
    """Apply penalties. Returns (final_score, status_hint, salary_status, lpa, notes)."""
    sc = int(s.get("match_score", 0) or 0)
    notes, hard = [], False
    if CFG["remote_only"] and s.get("fully_remote") is not True:
        sc -= 100; hard = True; notes.append("not fully remote")
    if s.get("remote_ok_from_india") is not True:
        sc -= 100; hard = True; notes.append("not open to India")
    emp = s.get("employment_type") or "unknown"
    if emp == "unknown" and job["employment"] == "full_time":
        emp = "full_time"
    if CFG["full_time_only"]:
        if emp in ("part_time", "contract", "internship"):
            sc -= 100; hard = True; notes.append(f"employment: {emp}")
        elif emp == "unknown":
            sc -= 15; notes.append("employment type unconfirmed")
    sal_status, lpa = salary_check(s, rates)
    if sal_status == "below":
        sc -= 100; hard = True; notes.append(f"salary ~{lpa} LPA < {CFG['min_ctc_lpa']} LPA")
    elif sal_status == "unknown":
        sc -= 10; notes.append("salary not listed - verify before applying")
    else:
        notes.append(f"salary ~{lpa} LPA")
    if s.get("reason"):
        notes.append(s["reason"])
    return sc, hard, sal_status, lpa, emp, "; ".join(notes)


# ---------- applying (Greenhouse only, optional) ----------
def apply_greenhouse(job, cover_letter):
    from playwright.sync_api import sync_playwright
    dry = CFG["auto_apply"].get("dry_run", True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        page = b.new_page()
        try:
            page.goto(job["url"], timeout=60000)
            page.wait_for_timeout(3000)
            frame = next((f for f in page.frames if "greenhouse" in f.url and f != page.main_frame), page)
            for sel, val in [("#first_name", PROFILE["first_name"]), ("#last_name", PROFILE["last_name"]),
                             ("#email", PROFILE["email"]), ("#phone", PROFILE["phone"])]:
                if frame.locator(sel).count():
                    frame.fill(sel, val)
            file_inputs = frame.locator("input[type=file]")
            if file_inputs.count() == 0:
                return "needs_review", "no file input found"
            file_inputs.first.set_input_files(str(ROOT / "resume.pdf"))
            empty = frame.evaluate("""() => [...document.querySelectorAll('input[required],textarea[required],select[required],[aria-required="true"]')]
                .filter(e => e.type!=='file' && e.type!=='hidden' && !e.value).map(e => e.id || e.name)""")
            if empty:
                return "needs_review", f"custom required fields: {empty[:5]}"
            if dry:
                return "dry_run_ok", "form filled, not submitted"
            frame.get_by_role("button", name=re.compile("submit", re.I)).click()
            page.wait_for_timeout(4000)
            return "applied", "submitted"
        except Exception as e:
            return "needs_review", f"apply error: {e}"
        finally:
            b.close()


# ---------- main ----------
def main():
    today = dt.date.today().isoformat()
    outdir = ROOT / "out" / today
    outdir.mkdir(parents=True, exist_ok=True)
    rates = fx_rates()

    jobs, stats = prefilter(fetch_all())
    print(f"{len(jobs)} new candidate jobs to score")
    applied = review = 0
    rejected = stats["hard_rejected"]
    lines = []

    for job in jobs:
        s = score(job)
        sc, hard, sal_status, lpa, emp, notes = evaluate(job, s, rates)
        row = dict(date=today, source=job["source"], company=job["company"], title=job["title"],
                   location=job["location"], employment=emp, salary_lpa=lpa if lpa is not None else "",
                   url=job["url"], score=sc, status="rejected" if hard else "skipped", notes=notes)
        if not hard and sc >= CFG["min_score_to_prepare"]:
            t = tailor(job)
            slug = re.sub(r"[^a-z0-9]+", "-", f"{job['company']}-{job['title']}".lower())[:60]
            (outdir / f"{slug}.md").write_text(
                f"# {job['title']} — {job['company']}\n{job['url']}\n\nFinal score: {sc}\nSalary (INR): "
                f"{lpa if lpa is not None else 'not listed'} LPA\nNotes: {notes}\n\n"
                f"## Tailored summary\n{t.get('tailored_summary','')}\n\n## Emphasize\n"
                + "\n".join(f"- {b}" for b in t.get("bullets_to_emphasize", []))
                + f"\n\n## Cover letter\n{t.get('cover_letter','')}\n")
            row["status"] = "needs_review"
            auto = CFG["auto_apply"]
            if (auto.get("enabled") and sc >= CFG["min_score_to_auto_apply"] and sal_status == "ok"
                    and emp == "full_time" and job["source"] == "greenhouse"
                    and applied < CFG["max_applications_per_run"]):
                row["status"], extra = apply_greenhouse(job, t.get("cover_letter", ""))
                row["notes"] += f"; {extra}"
            if row["status"] == "applied":
                applied += 1
            if row["status"] in ("needs_review", "dry_run_ok"):
                review += 1
                sal = f"{lpa} LPA" if lpa is not None else "salary n/a"
                lines.append(f"• {sc} | {job['title']} @ {job['company']} | {sal}\n  {job['url']}")
        elif hard:
            rejected += 1
        log_row(row)

    summary = (f"Job agent {today}: {stats['fetched']} fetched, {len(jobs)} scored, {applied} applied, {review} for you to review, "
               f"{rejected} rejected (not remote / not full-time / below {CFG['min_ctc_lpa']} LPA).")
    notify(summary + ("\n\n" + "\n".join(lines[:15]) if lines else ""))


if __name__ == "__main__":
    key = "GEMINI_API_KEY" if PROVIDER == "gemini" else "ANTHROPIC_API_KEY"
    if not os.getenv(key):
        sys.exit(f"Set {key} first.")
    main()
