import json
import os
import random
import re
import time
import requests
from bs4 import BeautifulSoup

# --- CONFIGURATION ---
KEYWORDS = '("Junior DevOps Engineer" OR "Junior DevOps" OR "Associate DevOps Engineer" OR "Entry Level DevOps Engineer")'
LOCATION = "India"
TIME_FILTER = "r3600"  # r86400 (24h) for your first test run; switch to r3600 (1h) after testing

BAD_TITLES = ["senior", "sr.", "lead", "principal", "staff", "architect", "manager", "director"]
MUST_HAVE_SKILLS = ["aws", "docker", "linux", "ci/cd", "kubernetes", "terraform", "jenkins", "github actions"]
EXCLUDE_PHRASES = ["5+ years", "6+ years", "7+ years", "8+ years", "10+ years"]

MAX_JD_CHECKS = 10
# ---------------------

URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
SEEN_FILE = "seen_jobs.json"

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

EXP_RE = re.compile(
    r"(?:(?:minimum|min\.?|at\s+least|up\s+to|over|more\s+than)\s+)?"
    r"\d{1,2}(?:\.\d+)?(?:\s*(?:-|–|—|to)\s*\d{1,2}(?:\.\d+)?)?\s*\+?\s*"
    r"(?:years?|yrs?)\b",
    re.IGNORECASE,
)

NOT_WORK_EXP_AFTER = re.compile(
    r"^\s*(?:of\s+)?(?:degree|bachelor|master|mba|b\.?\s?tech|b\.?\s?e\.?|m\.?\s?tech|"
    r"diploma|undergraduate|college|university|course|program|ago|warranty|lock-?in|bond)\b",
    re.IGNORECASE,
)

NOT_WORK_EXP_BEFORE = re.compile(
    r"\b(?:founded|established|incorporated|celebrat\w*|serving|in\s+business\s+for|"
    r"around\s+for|history\s+of|for\s+over)\s*$",
    re.IGNORECASE,
)

FRESHER_RE = re.compile(
    r"\b(?:freshers?|no\s+(?:prior\s+)?experience\s+(?:needed|required)|0\s+experience)\b",
    re.IGNORECASE,
)


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r") as f:
            return json.load(f)
    return []


def save_seen(seen_ids):
    with open(SEEN_FILE, "w") as f:
        json.dump(seen_ids[-500:], f, indent=2)


def send_telegram(session, message, silent=False):
    api_url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    resp = session.post(
        api_url,
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "disable_web_page_preview": True,
            "disable_notification": silent,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        print(f"Telegram error: {resp.status_code} - {resp.text}")


def has_keyword(text, keyword):
    return bool(re.search(rf"\b{re.escape(keyword)}\b", text))


def extract_posted_time(jd_soup):
    el = jd_soup.select_one("span.posted-time-ago__text")
    if el:
        txt = el.get_text(" ", strip=True)
        if txt:
            return txt
    return None


def extract_card_time(card):
    t = card.select_one("time")
    if t:
        txt = t.get_text(" ", strip=True)
        if txt:
            return txt
    return "Unknown"


def extract_seniority(jd_soup):
    for item in jd_soup.select("li.description__job-criteria-item"):
        header = item.select_one("h3.description__job-criteria-subheader")
        val = item.select_one("span.description__job-criteria-text")
        if header and val and "seniority" in header.get_text(strip=True).lower():
            return val.get_text(" ", strip=True)
    return "Not listed"


def extract_exact_experience(jd_box):
    if not jd_box:
        return "JD not found"

    # Re-parse a copy so original element stays untouched
    box = BeautifulSoup(str(jd_box), "html.parser")
    for br in box.select("br"):
        br.replace_with("\n")
    for block in box.select("li, p, div, h1, h2, h3, h4, tr"):
        block.insert_after("\n")

    raw_lines = box.get_text(separator=" ", strip=False)
    raw_lines = raw_lines.replace("\xa0", " ").replace("–", "-").replace("—", "-")

    parts = re.split(r"\n+|;\s*|•\s*|\.\s+(?=[A-Z])", raw_lines)
    snippets = []
    seen_snippets = set()

    for part in parts:
        line = re.sub(r"\s+", " ", part).strip(" -•:;,")
        if not line:
            continue

        for m in EXP_RE.finditer(line):
            before = line[max(0, m.start() - 30):m.start()]
            after = line[m.end():min(len(line), m.end() + 30)]

            if NOT_WORK_EXP_AFTER.search(after) or NOT_WORK_EXP_BEFORE.search(before):
                continue

            if len(line) <= 110:
                snippet = line
            else:
                s = max(0, m.start() - 25)
                e = min(len(line), m.end() + 70)
                snippet = ("…" if s > 0 else "") + line[s:e].strip() + ("…" if e < len(line) else "")

            key = snippet.lower()
            if key not in seen_snippets:
                seen_snippets.add(key)
                snippets.append(snippet)
                break

        if len(snippets) >= 3:
            break

    if len(snippets) == 1:
        return snippets[0]
    if snippets:
        return "\n  • " + "\n  • ".join(snippets)

    fresher = FRESHER_RE.search(raw_lines)
    if fresher:
        return fresher.group(0)

    return "Not stated in JD"


def get_job_details(session, job_id):
    detail_url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    resp = session.get(detail_url, timeout=20)
    if resp.status_code == 429:
        return "RATE_LIMITED"
    if resp.status_code != 200:
        return {
            "jd_text": "",
            "posted_time": None,
            "seniority": "Not listed",
            "exp_text": f"JD unavailable (HTTP {resp.status_code})",
        }

    soup = BeautifulSoup(resp.text, "html.parser")
    jd_el = soup.select_one("div.show-more-less-html__markup")
    jd_text = jd_el.get_text(" ", strip=True).lower() if jd_el else ""

    return {
        "jd_text": jd_text,
        "posted_time": extract_posted_time(soup),
        "seniority": extract_seniority(soup),
        "exp_text": extract_exact_experience(jd_el),
    }


def check_jobs():
    session = requests.Session()
    session.headers.update(HEADERS)

    params = {
        "keywords": KEYWORDS,
        "location": LOCATION,
        "f_TPR": TIME_FILTER,
        "sortBy": "DD",
        "start": 0,
    }

    resp = session.get(URL, params=params, timeout=20)
    if resp.status_code != 200:
        print(f"Search blocked or error: HTTP {resp.status_code}")
        send_telegram(session, f"⚠️ LinkedIn search returned HTTP {resp.status_code}. Will retry next cycle.", silent=True)
        return

    soup = BeautifulSoup(resp.text, "html.parser")
    cards = soup.select("div.base-card")
    seen = load_seen()
    seen_set = set(seen)
    seen_changed = False
    sent_count = 0
    jd_checks = 0

    for card in cards:
        urn = card.get("data-entity-urn", "")
        link_el = card.select_one("a.base-card__full-link")
        title_el = card.select_one("h3.base-search-card__title")
        company_el = card.select_one("h4.base-search-card__subtitle")
        loc_el = card.select_one("span.job-search-card__location")

        if not link_el or not title_el:
            continue

        clean_link = link_el["href"].split("?")[0]
        job_id = urn.split(":")[-1] if ":" in urn else clean_link.split("-")[-1]

        if job_id in seen_set:
            continue

        title = title_el.get_text(strip=True)
        title_lower = title.lower()

        if any(bad in title_lower for bad in BAD_TITLES):
            seen.append(job_id)
            seen_set.add(job_id)
            seen_changed = True
            continue

        if jd_checks >= MAX_JD_CHECKS:
            print("Reached MAX_JD_CHECKS; remaining jobs will be checked next cycle.")
            break

        time.sleep(random.uniform(2.0, 4.0))
        details = get_job_details(session, job_id)
        jd_checks += 1

        if details == "RATE_LIMITED":
            print("Hit HTTP 429 on JD fetch; stopping early for this cycle.")
            break

        jd_text = details["jd_text"]

        seen.append(job_id)
        seen_set.add(job_id)
        seen_changed = True

        if jd_text:
            if any(bad in jd_text for bad in EXCLUDE_PHRASES):
                continue
            if MUST_HAVE_SKILLS and not any(has_keyword(jd_text, s) for s in MUST_HAVE_SKILLS):
                continue

        company = company_el.get_text(strip=True) if company_el else "Unknown"
        location = loc_el.get_text(strip=True) if loc_el else "Unknown"
        posted_time = details["posted_time"] or extract_card_time(card)
        seniority = details["seniority"]
        exp_text = details["exp_text"]
        matched_skills = [s for s in MUST_HAVE_SKILLS if has_keyword(jd_text, s)] if jd_text else []
        skills_str = ", ".join(matched_skills) if matched_skills else "None"

        msg = (
            f"🚀 New DevOps Job\n\n"
            f"💼 Role: {title}\n"
            f"🏢 {company}\n"
            f"📍 {location}\n"
            f"🕒 {posted_time} | 📊 {seniority}\n"
            f"📝 Exp (JD): {exp_text}\n"
            f"🛠 Matched: {skills_str}\n"
            f"🔗 {clean_link}"
        )
        send_telegram(session, msg)
        sent_count += 1

    if seen_changed:
        save_seen(seen)

    if sent_count == 0:
        send_telegram(
            session,
            f"ℹ️ Checked LinkedIn ({len(cards)} listings scanned) — no new matching DevOps jobs right now.",
            silent=True,
        )

    print(f"Checked {len(cards)} cards | Read {jd_checks} JDs | Sent {sent_count} alerts.")


if __name__ == "__main__":
    check_jobs()
