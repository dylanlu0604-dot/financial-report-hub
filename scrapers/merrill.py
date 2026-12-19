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
RETRYABLE_STATUS = (403, 429, 500, 502, 503, 504)
BLOCK_COOLDOWN = 60      # 連續被擋時，先等一段時間再繼續
BLOCK_GIVE_UP = 8        # 冷卻後仍連續被擋這麼多次，就停止探測
probe_failures = Counter()
block_state = {"streak": 0, "cooled_down": False}


def probe(url, headers, timeout=15, want_content=False):
    """回傳 (狀態, 內容)。狀態為 'ok'、'404' 或其他失敗原因，失敗原因會記錄下來方便排查。"""
    if block_state["cooled_down"] and block_state["streak"] >= BLOCK_GIVE_UP:
        probe_failures["連續被擋，略過"] += 1
        return "blocked", None
    if not block_state["cooled_down"] and block_state["streak"] >= BLOCK_GIVE_UP:
        print(f"    ⏳ 連續 {block_state['streak']} 次被擋，等待 {BLOCK_COOLDOWN} 秒後再試...")
        time.sleep(BLOCK_COOLDOWN)
        block_state.update(streak=0, cooled_down=True)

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
                block_state["streak"] = 0
                return "404", None
            if res.status_code == 200:
                if want_content:
                    if res.content[:4] == b"%PDF":
                        block_state["streak"] = 0
                        return "ok", res.content
                    reason = "200 但不是 PDF"
                else:
                    if "application/pdf" in res.headers.get("Content-Type", "").lower():
                        block_state["streak"] = 0
                        return "ok", None
                    reason = f"200 但 Content-Type={res.headers.get('Content-Type', '')[:40]}"
                break
            reason = f"HTTP {res.status_code}"
            if res.status_code not in RETRYABLE_STATUS:
                break
            time.sleep(3 * (attempt + 1))
        finally:
            res.close()
    if reason and (reason.startswith("HTTP 403") or reason.startswith("HTTP 429")):
        block_state["streak"] += 1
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


def is_blocked_for_good():
    return block_state["cooled_down"] and block_state["streak"] >= BLOCK_GIVE_UP


def probe_viewpoint_month(target, headers):
    """回傳 (報告或 None, 是否有非 404 的失敗)。"""
    month_tag = target.strftime("%b%Y")  # 名稱固定用縮寫，例如 Apr2026
    uncertain = False
    for url in viewpoint_candidate_urls(target):
        status, content = probe(url, headers, want_content=True)
        if status != "ok":
            uncertain = uncertain or status != "404"
            continue
        date_str = extract_as_of_date(content) or target.strftime("%Y-%m-%d")
        print(f"    ✅ 命中目標: 發現 {month_tag} 的 Viewpoint 報告！(寶誥日期 {date_str})")
        return {
            "Source": "Merrill Lynch (Viewpoint)",
            "Date": date_str,
            "Name": f"Viewpoint ({month_tag})",
            "Link": url,
            "Type": "PDF"
        }, False
    return None, uncertain


def scrape_viewpoint(headers):
    print("🔍 正在爬取 Merrill Lynch (美林) - ML Viewpoint (過去 6 個月)...")
    reports = []
    today = datetime.now()

    targets = []
    for i in range(7):
        # 往前回推 i 個月 (用每月 1 號避免跨月誤差)
        target = (today.replace(day=1) - timedelta(days=i * 30)).replace(day=1)
        if all(t.strftime("%b%Y") != target.strftime("%b%Y") for t in targets):
            targets.append(target)

    retry = []
    for target in targets:
        report, uncertain = probe_viewpoint_month(target, headers)
        if report:
            reports.append(report)
        elif uncertain:
            retry.append(target)

    # 被擋或逾時的月份，最後再試一次
    if retry and not is_blocked_for_good():
        print(f"    🔄 重新嘗試 {len(retry)} 個被擋的月份...")
        for target in retry:
            report, _ = probe_viewpoint_month(target, headers)
            if report:
                reports.append(report)

    report_probe_failures("ML Viewpoint")
    print(f"  ✅ ML Viewpoint 最終成功收錄 {len(reports)} 篇【真實 PDF 報告】")
    return reports

# ==========================================
# 🕷️ 主爬蟲程式：Merrill Lynch (美林 CMO)
# ==========================================
def scrape():
    print(f"🔍 正在爬取 Merrill Lynch (美林) - 🎯 啟動 URL 規律盲測探測模式 (過去 {REPORT_WINDOW_DAYS} 天)...")
    reports = []
    block_state.update(streak=0, cooled_down=False)
    probe_failures.clear()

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
    candidates = []
    for i in range(REPORT_WINDOW_DAYS + 1):
        target_date = today - timedelta(days=i)
        # 美林 CMO 的網址日期格式為：MM-DD-YYYY (例如 02-17-2026)
        mm_dd_yyyy = target_date.strftime("%m-%d-%Y")
        date_str = target_date.strftime("%Y-%m-%d")
        url = f"https://mlaem.fs.ml.com/content/dam/ML/ecomm/pdf/CMO_Merrill_{mm_dd_yyyy}_ada.pdf"
        candidates.append((date_str, url))

    def probe_cmo(batch):
        failed = []
        for date_str, url in batch:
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
            elif status != "404":
                failed.append((date_str, url))
        return failed

    failed = probe_cmo(candidates)
    # 被擋或逾時的日期，最後再試一次
    if failed and not is_blocked_for_good():
        print(f"    🔄 重新嘗試 {len(failed)} 個被擋的日期...")
        probe_cmo(failed)
    reports.sort(key=lambda r: r["Date"], reverse=True)

    report_probe_failures("CMO")
    print(f"  ✅ Merrill Lynch 最終成功收錄 {len(reports)} 篇【真實 PDF 報告】")

    # 🌟 一併探測每月的 ML Viewpoint 報告
    reports.extend(scrape_viewpoint(headers))

    return reports

if __name__ == "__main__":
    scrape()
