"""
Event Scraper — 自動抓取科技展會日期，結合台灣供應鏈模板產生 events.json

策略：
  1. 供應鏈對應關係相對穩定（年年差不多），用模板維護
  2. 展會日期每年變動，用爬蟲從官網 / 可靠來源抓取
  3. 優先使用已人工核對的官方日期；爬蟲失敗時保留已確認／擷取的日期，否則標示估計值
  4. 整合進 GitHub Actions 週排程（每週一跑一次）
"""

import json
import os
import re
import datetime

# --- Configuration ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EVENTS_JSON_PATH = os.path.join(BASE_DIR, "events.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
}

# --- 1. Supply Chain Templates (stable year-over-year) ---
# These map each conference to its relevant US/TW stock ecosystem.
# Only the dates change yearly; the supply chains are relatively constant.

CONFERENCE_TEMPLATES = [
    {
        "id": "ces",
        "event": "CES 消費電子展",
        "theme": "AI 硬體 / 智慧家庭 / 電動車",
        "description": "全球最大消費電子展。聚焦 AI PC、穿戴裝置與車用電子新品發表。",
        "scrape_url": "https://www.ces.tech/",
        "typical_month": 1,  # January
        "typical_duration_days": 4,
        "supply_chain": [
            {"us_symbol": "NVDA", "us_name": "輝達", "tw_tickers": ["2330", "2454", "3231"], "tw_sector": "AI 晶片"},
            {"us_symbol": "INTC", "us_name": "英特爾", "tw_tickers": ["2357", "2353"], "tw_sector": "PC 供應鏈"}
        ]
    },
    {
        "id": "mwc",
        "event": "MWC 世界行動通訊大會",
        "theme": "6G / Wi-Fi 7 / 邊緣 AI",
        "description": "全球最大通訊展。聚焦非地面網路 (NTN) 與終端 AI 應用。觀察網通設備升級潮。",
        "scrape_url": "https://www.mwcbarcelona.com/",
        "typical_month": 2,  # Late February
        "typical_duration_days": 4,
        "supply_chain": [
            {"us_symbol": "QCOM", "us_name": "高通", "tw_tickers": ["2454", "2379", "3105"], "tw_sector": "IC 設計"},
            {"us_symbol": "AVGO", "us_name": "博通", "tw_tickers": ["5388", "6285"], "tw_sector": "網通設備"}
        ]
    },
    {
        "id": "gtc",
        "event": "NVIDIA GTC 大會",
        "theme": "Blackwell Ultra / Rubin GPU / AI 推論",
        "description": "AI 界的伍茲塔克。黃仁勳揭曉下一代 AI 推論晶片與 Sovereign AI 戰略。",
        "scrape_url": "https://www.nvidia.com/gtc/",
        "typical_month": 3,  # March
        "typical_duration_days": 4,
        "supply_chain": [
            {"us_symbol": "NVDA", "us_name": "輝達", "tw_tickers": ["2330", "2382", "3231", "6669"], "tw_sector": "AI 伺服器"},
            {"us_symbol": "SMCI", "us_name": "美超微", "tw_tickers": ["2376", "2324"], "tw_sector": "伺服器代工"}
        ]
    },
    {
        "id": "google_io",
        "event": "Google I/O 開發者大會",
        "theme": "Gemini / Android / AI Agent",
        "description": "Google 軟體火力展示。關注 Pixel 手機的 AI 整合與各種 Agent 應用。",
        "scrape_url": "https://io.google/",
        "typical_month": 5,  # May
        "typical_duration_days": 2,
        "supply_chain": [
            {"us_symbol": "GOOGL", "us_name": "Alphabet", "tw_tickers": ["2357", "2498"], "tw_sector": "安卓生態系"}
        ]
    },
    {
        "id": "computex",
        "event": "Computex 台北國際電腦展",
        "theme": "AI PC / Copilot+ / 伺服器",
        "description": "台灣主場優勢。AMD, Intel, Qualcomm 執行長齊聚台北，發布 AI PC 新品。",
        "scrape_url": "https://www.computextaipei.com.tw/",
        "typical_month": 6,  # June
        "typical_duration_days": 5,
        "supply_chain": [
            {"us_symbol": "MSFT", "us_name": "微軟", "tw_tickers": ["2353", "2357", "2301"], "tw_sector": "AI PC 供應鏈"},
            {"us_symbol": "AMD", "us_name": "超微", "tw_tickers": ["2330", "3711"], "tw_sector": "HPC 運算"}
        ]
    },
    {
        "id": "wwdc",
        "event": "Apple WWDC 開發者大會",
        "theme": "iOS / macOS / Siri LLM",
        "description": "蘋果 AI 戰略關鍵時刻。預期發布裝置端 (On-device) AI 新功能。",
        "scrape_url": "https://developer.apple.com/wwdc/",
        "typical_month": 6,  # June
        "typical_duration_days": 5,
        "supply_chain": [
            {"us_symbol": "AAPL", "us_name": "蘋果", "tw_tickers": ["2317", "3008", "4938"], "tw_sector": "蘋果供應鏈"}
        ]
    },
    {
        "id": "ifa",
        "event": "IFA 柏林消費電子展",
        "theme": "家電 / IoT / 穿戴裝置",
        "description": "歐洲最大消費電子展。聚焦智慧家庭、穿戴裝置與永續科技。",
        "scrape_url": "https://www.ifa-berlin.com/",
        "typical_month": 9,  # September
        "typical_duration_days": 5,
        "supply_chain": [
            {"us_symbol": "GOOGL", "us_name": "Alphabet", "tw_tickers": ["2317", "2357"], "tw_sector": "消費電子"}
        ]
    }
]



# Official conference/expo dates manually verified 2026-12-29.
# Year-specific overrides are authoritative until reviewed against a new official announcement.
# GTC excludes the March 14 pre-conference workshops.
OFFICIAL_DATES = {
    ("ces", 2027): ("2027-01-06", "2027-01-09", "https://www.ces.tech/About-CES/About-CES/"),
    ("mwc", 2027): ("2027-03-01", "2027-03-04", "https://www.mwcbarcelona.com/about"),
    ("gtc", 2027): ("2027-03-15", "2027-03-18", "https://www.nvidia.com/gtc/faq/"),
}


def _valid_range(start, end, year):
    return start.year == year and end.year == year and start <= end


def _stored_range(event, year):
    try:
        start = datetime.date.fromisoformat(event["date"])
        end = datetime.date.fromisoformat(event["end_date"])
        return (start, end) if _valid_range(start, end, year) else None
    except (ValueError, TypeError, KeyError):
        return None


def _load_previous_events():
    # A missing file is normal on a clean setup. Do not overwrite a corrupt existing file.
    try:
        with open(EVENTS_JSON_PATH, encoding="utf-8") as f:
            events = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(events, list):
        raise ValueError("events.json must contain a list")
    return {event["event"]: event for event in events}


# --- 2. Date Scraping Functions ---

def _extract_dates_from_text(text, year):
    """Return a unique, valid date range for the requested year, not the first range on the page."""
    month = r"(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    dash = r"\s*[-–—]\s*"
    patterns = [
        (month + r"\.?\s+(\d{1,2})" + dash + r"(\d{1,2}),?\s*(\d{4})", "same"),
        (r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})" + dash + r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})", "iso"),
        (month + r"\.?\s+(\d{1,2})" + dash + month + r"\.?\s+(\d{1,2}),?\s*(\d{4})", "cross"),
        # European ordering, e.g. 1 - 4 March, 2027.
        (r"(\d{1,2})" + dash + r"(\d{1,2})\s+" + month + r"\.?,?\s*(\d{4})", "day_first"),
    ]

    def month_number(value):
        return datetime.datetime.strptime(value[:3], "%b").month

    candidates = set()
    for pattern, kind in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            try:
                groups = match.groups()
                if kind == "iso":
                    y1, m1, d1, y2, m2, d2 = map(int, groups)
                    start, end = datetime.date(y1, m1, d1), datetime.date(y2, m2, d2)
                elif kind == "cross":
                    m1, d1, m2, d2, yr = groups
                    start = datetime.date(int(yr), month_number(m1), int(d1))
                    end = datetime.date(int(yr), month_number(m2), int(d2))
                else:
                    if kind == "day_first":
                        d1, d2, m, yr = groups
                    else:
                        m, d1, d2, yr = groups
                    start = datetime.date(int(yr), month_number(m), int(d1))
                    end = datetime.date(int(yr), month_number(m), int(d2))
                if _valid_range(start, end, year):
                    candidates.add((start, end))
            except ValueError:
                continue
    # Multiple different dates can indicate workshops, registration dates, or old announcements.
    return next(iter(candidates)) if len(candidates) == 1 else None


def scrape_conference_dates(conf, target_year):
    """
    Try to scrape dates for a conference from its official website.
    Returns (start_date, end_date) or None on failure.
    """
    url = conf.get("scrape_url")
    conf_id = conf.get("id", "unknown")

    if not url:
        return None

    try:
        import requests
        from bs4 import BeautifulSoup

        resp = requests.get(url, headers=HEADERS, timeout=10, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # Get all visible text
        page_text = soup.get_text(separator=" ", strip=True)

        # Look for dates mentioning the target year
        result = _extract_dates_from_text(page_text, target_year)
        if result:
            start, end = result
            if start.year == target_year:
                print(f"   ✅ [{conf_id}] Scraped: {start} ~ {end}")
                return start, end

        # Also check meta tags, title, and og:description
        for meta in soup.find_all("meta"):
            content = meta.get("content", "")
            result = _extract_dates_from_text(content, target_year)
            if result:
                start, end = result
                if start.year == target_year:
                    print(f"   ✅ [{conf_id}] Scraped from meta: {start} ~ {end}")
                    return start, end

        print(f"   ⚠️ [{conf_id}] No {target_year} dates found on {url}")
        return None

    except Exception as e:
        print(f"   ⚠️ [{conf_id}] Scrape failed: {e}")
        return None


def estimate_dates(conf, target_year):
    """
    Estimate conference dates based on typical month and duration.
    Uses the first Monday of the typical month as a heuristic.
    """
    month = conf["typical_month"]
    duration = conf.get("typical_duration_days", 4)

    # Find the first Monday of that month
    first_day = datetime.date(target_year, month, 1)
    # Shift to first Monday (weekday 0 = Monday)
    days_until_monday = (7 - first_day.weekday()) % 7
    if days_until_monday == 0 and first_day.weekday() != 0:
        days_until_monday = 7
    first_monday = first_day + datetime.timedelta(days=max(days_until_monday, 0))
    if first_monday.day == 1 and first_monday.weekday() == 0:
        pass  # It's already Monday the 1st
    elif first_monday.day > 7:
        first_monday = first_day  # fallback

    # For most conferences, use the 2nd or 3rd week
    start = first_monday + datetime.timedelta(days=7)  # 2nd week
    end = start + datetime.timedelta(days=duration - 1)

    return start, end


# --- 3. Main Pipeline ---

def select_dates(conf, year, previous):
    """Keep explicit official dates; never replace a valid prior sourced range with a guess."""
    official = OFFICIAL_DATES.get((conf["id"], year))
    if official:
        start, end, source = official
        return datetime.date.fromisoformat(start), datetime.date.fromisoformat(end), "official", source

    result = scrape_conference_dates(conf, year)
    if result and _valid_range(*result, year):
        return (*result, "scraped", conf["scrape_url"])

    if previous and previous.get("date_status") in ("official", "scraped") and previous.get("date_source"):
        saved = _stored_range(previous, year)
        if saved:
            print(f"   [{conf['id']}] Scrape unavailable; retaining previous sourced dates")
            return (*saved, previous["date_status"], previous["date_source"])

    start, end = estimate_dates(conf, year)
    print(f"   [{conf['id']}] Estimated dates: {start} ~ {end}")
    return start, end, "estimated", None


def generate_events(target_year=None):
    """Scrape dates + merge with supply chain templates → events.json."""
    now = datetime.datetime.now()
    if target_year is None:
        target_year = now.year

    print(f"[Event Scraper] Scanning conferences for {target_year}...")
    previous_events = _load_previous_events()
    events = []
    years_to_scan = [target_year]
    if now.month >= 9:
        years_to_scan.append(target_year + 1)

    for year in years_to_scan:
        for conf in CONFERENCE_TEMPLATES:
            name = f"{conf['event']} {year}"
            start_date, end_date, date_status, date_source = select_dates(
                conf, year, previous_events.get(name)
            )

            # Build event entry (same structure as events.json)
            event = {
                "event": f"{conf['event']} {year}",
                "date": start_date.strftime("%Y-%m-%d"),
                "end_date": end_date.strftime("%Y-%m-%d"),
                "date_status": date_status,
                "date_source": date_source,
                "theme": conf["theme"],
                "description": conf["description"],
                "supply_chain": conf["supply_chain"]
            }
            events.append(event)

    # Sort by date
    events.sort(key=lambda e: e["date"])

    # Save
    tmp_path = EVENTS_JSON_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, EVENTS_JSON_PATH)

    print(f"✅ [Event Scraper] Generated {len(events)} events → {EVENTS_JSON_PATH}")
    return events


if __name__ == "__main__":
    generate_events()
