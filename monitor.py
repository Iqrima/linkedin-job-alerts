import csv
import json
import os
import random
import re
import time

import requests
from bs4 import BeautifulSoup

# --- CONFIGURATION ---
KEYWORDS = (
    '("Junior DevOps Engineer" OR "Junior DevOps" OR "Associate DevOps Engineer" '
    'OR "Entry Level DevOps Engineer" OR "Junior Cloud Engineer" '
    'OR "Junior Site Reliability Engineer")'
)
LOCATION = "India"
TIME_FILTER = "r10800"  # last 3 hours; duplicates are skipped using SEEN_FILE

# each skill lists its other spellings, so "k8s" + "kubernetes" counts once
SKILLS = {
    "aws": ["aws"], "azure": ["azure"], "gcp": ["gcp", "google cloud"],
    "docker": ["docker"], "linux": ["linux"], "bash": ["bash", "shell scripting"],
    "ci/cd": ["ci/cd", "ci-cd"], "kubernetes": ["kubernetes", "k8s"],
    "terraform": ["terraform"], "ansible": ["ansible"], "helm": ["helm"],
    "jenkins": ["jenkins"], "github actions": ["github actions"],
    "gitlab ci": ["gitlab ci", "gitlab-ci"], "prometheus": ["prometheus"], "grafana": ["grafana"],
}
MIN_SKILLS = 2          # skills a JD must mention
MAX_REQUIRED_YEARS = 2  # skip jobs asking for a minimum above this

MAX_PAGES = 2
MAX_JD_CHECKS = 10
# ---------------------

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"
SEEN_FILE = "seen_jobs.json"
REJECTED_FILE = "rejected_jobs.csv"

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

BAD_TITLE_RE = re.compile(
    r"\b(senior|sr|lead|principal|staff|architect|manager|director)\b", re.IGNORECASE
)

# "5+ years of experience", "3-5 yrs experience" (captures the lower number)
YEARS_THEN_EXP = re.compile(
    r"(?<![\d.])(?<!up to )(\d{1,2})(?:\.\d+)?\s*\+?\s*(?:(?:-|–|—|to)\s*\d{1,2}(?:\.\d+)?\s*\+?\s*)?"
    r"(?:years?|yrs?)\b[^.]{0,40}?\bexp(?:erience)?\b",
    re.IGNORECASE,
)
# "Experience: 5 years", "experience required - 4+ yrs"
EXP_THEN_YEARS = re.compile(
    r"\bexperience(?:\s+required)?\s*[:\-–]\s*(?:(?:minimum|min\.?|at least)\s*)?"
    r"(\d{1,2})(?:\.\d+)?\s*\+?\s*(?:(?:-|–|—|to)\s*\d{1,2}(?:\.\d+)?\s*\+?\s*)?(?:years?|yrs?)\b",
    re.IGNORECASE,
)


def load_seen():
    try:
        with open(SEEN_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_seen(seen):
    tmp = SEEN_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(seen[-2000:], f, indent=2)
    os.replace(tmp, SEEN_FILE)  # never leaves a half-written file


def fetch(session, url, **kwargs):
    """GET that returns None on network errors instead of crashing."""
    try:
        return session.get(url, timeout=20, **kwargs)
    except requests.RequestException as e:
        print(f"Request failed: {type(e).__name__}")
        return None


def send_telegram(session, message, silent=False):
    try:
        resp = session.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True,
                "disable_notification": silent,
            },
            timeout=15,
        )
    except requests.RequestException as e:
        print(f"Telegram failed: {type(e).__name__}")  # full error would expose the token
        return False
    if resp.status_code != 200:
        print(f"Telegram error: {resp.status_code} - {resp.text}")
    return resp.status_code == 200


# "4 years hands-on with AWS": no word "experience", but clearly about work
YEARS_THEN_SKILL = re.compile(
    r"(?<![\d.])(?<!up to )(\d{1,2})(?:\.\d+)?\s*\+?\s*(?:(?:-|–|—|to)\s*\d{1,2}(?:\.\d+)?\s*\+?\s*)?"
    r"(?:years?|yrs?)\b[^.]{0,30}?(?:hands[- ]on|\b(?:"
    + "|".join(re.escape(a) for names in SKILLS.values() for a in names)
    + r"|devops)\b)",
    re.IGNORECASE,
)

# lines that mention years but are not a requirement
IGNORE_LINE = re.compile(
    r"\b(?:preferred|nice to have|good to have|a plus|our company|we have|founded|established|"
    r"in business|serving)\b|\d\s*-?\s*years?[\s-]+(?:of\s+)?(?:an?\s+)?(?:(?:engineering|cs)\s+)?(?:bachelor|degree|b\.?tech)",
    re.IGNORECASE,
)


def jd_to_text(element):
    """Keep each bullet or paragraph on its own line."""
    for tag in element.select("br"):
        tag.replace_with("\n")
    for tag in element.select("li, p, div"):
        tag.insert_after("\n")
    return element.get_text(" ").replace("\xa0", " ")


def experience_lines(jd_text):
    """Yield (line, years) for lines that state a real experience requirement."""
    for line in re.split(r"\n|;|•|\.\s+(?=[A-Z])", jd_text):
        if IGNORE_LINE.search(line):
            continue
        years = [
            int(y)
            for pattern in (YEARS_THEN_EXP, EXP_THEN_YEARS, YEARS_THEN_SKILL)
            for y in pattern.findall(line)
        ]
        if years:
            yield " ".join(line.split())[:120], years


def senior_line(jd_text):
    """Return the line that asks for too many years, or None."""
    for line, years in experience_lines(jd_text):
        if max(years) > MAX_REQUIRED_YEARS:
            return line
    return None


def matched_skills(jd_text):
    return [
        skill for skill, names in SKILLS.items()
        if any(re.search(rf"\b{re.escape(n)}\b", jd_text, re.IGNORECASE) for n in names)
    ]


def log_rejected(title, reason, link):
    rows = []
    if os.path.exists(REJECTED_FILE):
        with open(REJECTED_FILE, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))[1:]
    rows = (rows + [[title, reason, link]])[-300:]  # keep the file small
    with open(REJECTED_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["title", "reason", "link"])
        writer.writerows(rows)


def text_of(parent, selector, default="Unknown"):
    el = parent.select_one(selector)
    return el.get_text(" ", strip=True) if el else default


def extract_seniority(soup):
    for item in soup.select("li.description__job-criteria-item"):
        if "seniority" in text_of(item, "h3", "").lower():
            return text_of(item, "span", "Not listed")
    return "Not listed"


def search_jobs(session):
    cards, start = [], 0
    params = {"keywords": KEYWORDS, "location": LOCATION, "f_TPR": TIME_FILTER, "sortBy": "DD"}
    for page_no in range(MAX_PAGES):
        resp = fetch(session, SEARCH_URL, params={**params, "start": start})
        if resp is None or resp.status_code != 200:
            if page_no == 0 and (resp is None or resp.status_code != 429):
                status = resp.status_code if resp is not None else "network error"
                send_telegram(session, f"⚠️ LinkedIn search failed ({status}).", silent=True)
            print(f"Search stopped on page {page_no + 1}.")
            break
        page = BeautifulSoup(resp.text, "html.parser").select("div.base-card")
        if not page:
            break
        cards += page
        start += len(page)
        time.sleep(random.uniform(2, 4))
    return cards


def check_jobs():
    session = requests.Session()
    session.headers.update(HEADERS)

    cards = search_jobs(session)
    seen = load_seen()
    seen_set = set(seen)
    jd_checks = sent = 0

    def mark_seen(job_id):
        seen.append(job_id)
        seen_set.add(job_id)
        save_seen(seen)

    for card in cards:
        link_el = card.select_one("a.base-card__full-link")
        title = text_of(card, "h3.base-search-card__title", "")
        if not link_el or not title:
            continue

        link = link_el["href"].split("?")[0]
        urn = card.get("data-entity-urn", "")
        job_id = urn.split(":")[-1] if ":" in urn else link.split("-")[-1]

        if job_id in seen_set:
            continue
        if BAD_TITLE_RE.search(title):
            log_rejected(title, "senior title", link)
            mark_seen(job_id)
            continue
        if jd_checks >= MAX_JD_CHECKS:
            break

        time.sleep(random.uniform(2, 4))
        resp = fetch(session, DETAIL_URL.format(job_id))
        jd_checks += 1

        if resp is not None and resp.status_code == 429:
            print("Rate limited; stopping this run.")
            break
        if resp is None or resp.status_code != 200:
            continue  # not marked seen, so it can be retried

        soup = BeautifulSoup(resp.text, "html.parser")
        jd_el = soup.select_one("div.show-more-less-html__markup")
        jd_text = jd_to_text(jd_el).strip() if jd_el else ""
        if not jd_text:
            continue  # retry later rather than skip the filters

        skills = matched_skills(jd_text)
        line = senior_line(jd_text)
        if line or len(skills) < MIN_SKILLS:
            reason = f"experience: {line}" if line else f"only {len(skills)} skill(s)"
            log_rejected(title, reason, link)
            mark_seen(job_id)
            continue

        years = [text for text, _ in experience_lines(jd_text)]
        posted = text_of(soup, "span.posted-time-ago__text", text_of(card, "time"))
        message = (
            f"🚀 New DevOps Job\n\n"
            f"💼 Role: {title}\n"
            f"🏢 {text_of(card, 'h4.base-search-card__subtitle')}\n"
            f"📍 {text_of(card, 'span.job-search-card__location')}\n"
            f"🕒 {posted} | 📊 {extract_seniority(soup)}\n"
            f"📝 Exp (JD): {'; '.join(years[:3]) or 'Not detected, check JD'}\n"
            f"🛠 Matched: {', '.join(skills)}\n"
            f"🔗 {link}"
        )
        if send_telegram(session, message):
            mark_seen(job_id)
            sent += 1

    save_seen(seen)
    print(f"Found {len(cards)} cards | Read {jd_checks} JDs | Sent {sent} alerts.")


if __name__ == "__main__":
    check_jobs()
