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
TIME_FILTER = "r86400"  # r86400 (24h) for your first test run; switch to r3600 (1h) after testing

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


def get_job_description(session, job_id):
    detail_url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    resp = session.get(detail_url, timeout=20)
    if resp.status_code == 429:
        return "RATE_LIMITED"
    if resp.status_code != 200:
        return ""
    soup = BeautifulSoup(resp.text, "html.parser")
    jd_el = soup.select_one("div.show-more-less-html__markup")
    return jd_el.get_text(" ", strip=True).lower() if jd_el else ""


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
        jd_text = get_job_description(session, job_id)
        jd_checks += 1

        if jd_text == "RATE_LIMITED":
            print("Hit HTTP 429 on JD fetch; stopping early for this cycle.")
            break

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

        msg = f"🚀 New DevOps Job\n\n{title}\n🏢 {company}\n📍 {location}\n🔗 {clean_link}"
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