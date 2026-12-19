import io
import re
import time
from collections import Counter
import requests
from datetime import datetime, timedelta
from scrapers.utils import REPORT_WINDOW_DAYS

RSS_SOURCES = ("Merrill Lynch (CMO)", "Merrill Lynch (Viewpoint)")

MONTH_MAP = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}

# ==========================================
# 🗓️ 從 PDF 內文擷取寶誥日期
# 內文範例："All data, projections and opinions are as of April 7, 2026 and subject to change."
# ==========================================
def extract_as_of_date(pdf_bytes):
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            text = ""
            for page in pdf.pages:
                text += (page.extract_text() or "") + "\n"
    except Exception:
        return None

    m = re.search(
        r"as of\s+([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    month = MONTH_MAP.get(m.group(1).lower())
    if not month:
        return None
    return f"{int(m.group(3))}-{month:02d}-{int(m.group(2)):02d}"

# ==========================================
# 🕷️ ML Viewpoint (每月一篇) 探測
# 檔名格式不固定：月份可能是縮寫或全名 (Apr2026 / June2026)，
# 後綴可能是 _eComm、_eComm_ada、_ada 或沒有後綴。
# ==========================================
VIEWPOINT_BASE = "https://mlaem.fs.ml.com/content/dam/ML/ecomm/pdf/ML_Viewpoint_"
VIEWPOINT_SUFFIXES = ("_eComm", "_eComm_ada", "_ada", "")


def viewpoint_candidate_urls(target):
    month_tags = []
    for tag in (target.strftime("%b%Y"), target.strftime("%B%Y")):
        if tag not in month_tags:
            month_tags.append(tag)
    for tag in month_tags:
        for suffix in VIEWPOINT_SUFFIXES:
            yield f"{VIEWPOINT_BASE}{tag}{suffix}.pdf"


PROBE_RETRIES = 2
probe_failures = Counter()


def probe(url, headers, timeout=15, want_content=False):
    """回傳 (狀態, 內容)。狀態為 'ok'、'404' 或其他失敗原因，失敗原因會記錄下來方便排查。"""
    reason = None
    for attempt in range(PROBE_RETRIES + 1):
        try:
            res = requests.get(url, headers=headers, timeout=timeout, stream=not want_content)
        except requests.exceptions.RequestException as e:
            reason = type(e).__name__
            time.sleep(1 + attempt)
            continue
        try:
            if res.status_code == 404:
                return "404", None
            if res.status_code == 200:
                if want_content:
                    if res.content[:4] == b"%PDF":
                        return "ok", res.content
                    reason = "200 但不是 PDF"
                else:
                    if "application/pdf" in res.headers.get("Content-Type", "").lower():
                        return "ok", None
                    reason = f"200 但 Content-Type={res.headers.get('Content-Type', '')[:40]}"
                break
            reason = f"HTTP {res.status_code}"
            if res.status_code not in (429, 500, 502, 503, 504):
                break
            time.sleep(1 + attempt)
        finally:
            res.close()
    probe_failures[reason] += 1
    return reason, None


def fetch_pdf(url, headers):
    status, content = probe(url, headers, want_content=True)
    return content if status == "ok" else None


def report_probe_failures(label):
    if probe_failures:
        detail = "、".join(f"{k} ×{v}" for k, v in probe_failures.most_common())
        print(f"    ⚠️ {label} 有連線失敗（不含 404）：{detail}")
    probe_failures.clear()


def scrape_viewpoint(headers):
    print("🔍 正在爬取 Merrill Lynch (美林) - ML Viewpoint (過去 6 個月)...")
    reports = []
    today = datetime.now()

    seen_months = set()
    for i in range(7):
        # 往前回推 i 個月 (用每月 1 號避免跨月誤差)
        target = (today.replace(day=1) - timedelta(days=i * 30)).replace(day=1)
        month_tag = target.strftime("%b%Y")  # 名稱固定用縮寫，例如 Apr2026
        if month_tag in seen_months:
            continue
        seen_months.add(month_tag)

        for url in viewpoint_candidate_urls(target):
            content = fetch_pdf(url, headers)
            if not content:
                continue
            date_str = extract_as_of_date(content) or target.strftime("%Y-%m-%d")
            reports.append({
                "Source": "Merrill Lynch (Viewpoint)",
                "Date": date_str,
                "Name": f"Viewpoint ({month_tag})",
                "Link": url,
                "Type": "PDF"
            })
            print(f"    ✅ 命中目標: 發現 {month_tag} 的 Viewpoint 報告！(寶誥日期 {date_str})")
            break

    report_probe_failures("ML Viewpoint")
    print(f"  ✅ ML Viewpoint 最終成功收錄 {len(reports)} 篇【真實 PDF 報告】")
    return reports

# ==========================================
# 🕷️ 主爬蟲程式：Merrill Lynch (美林 CMO)
# ==========================================
def scrape():
    print(f"🔍 正在爬取 Merrill Lynch (美林) - 🎯 啟動 URL 規律盲測探測模式 (過去 {REPORT_WINDOW_DAYS} 天)...")
    reports = []
    
    # 🌟 升級版 Headers：加入更多的瀏覽器特徵，讓自己看起來像個正常人
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.ml.com/",
        "Connection": "keep-alive"
    }

    today = datetime.now()
    
    # 迴圈包含今天與之前 REPORT_WINDOW_DAYS 天
    for i in range(REPORT_WINDOW_DAYS + 1):
        target_date = today - timedelta(days=i)
        
        # 美林 CMO 的網址日期格式為：MM-DD-YYYY (例如 02-17-2026)
        mm_dd_yyyy = target_date.strftime("%m-%d-%Y")
        date_str = target_date.strftime("%Y-%m-%d")
        
        url = f"https://mlaem.fs.ml.com/content/dam/ML/ecomm/pdf/CMO_Merrill_{mm_dd_yyyy}_ada.pdf"
        
        status, _ = probe(url, headers, timeout=10)
        if status == "ok":
            reports.append({
                "Source": "Merrill Lynch (CMO)",
                "Date": date_str,
                "Name": f"Capital Market Outlook ({date_str})",
                "Link": url,
                "Type": "PDF"
            })
            print(f"    ✅ 命中目標: 發現 {date_str} 的 CMO 報告！")

    report_probe_failures("CMO")
    print(f"  ✅ Merrill Lynch 最終成功收錄 {len(reports)} 篇【真實 PDF 報告】")

    # 🌟 一併探測每月的 ML Viewpoint 報告
    reports.extend(scrape_viewpoint(headers))

    return reports

if __name__ == "__main__":
    scrape()
