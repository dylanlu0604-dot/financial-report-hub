import re
import urllib.parse
import requests
from email.utils import parsedate_to_datetime
from bs4 import BeautifulSoup
from datetime import datetime

# ==========================================
# 🛠️ 輔助工具函式
# ==========================================
def clean_title(title):
    return re.sub(r'\s+', ' ', title).strip() if title else ""

def parse_english_date(date_text):
    date_text = re.sub(r'\s+', ' ', date_text).strip().replace(',', '').replace('.', '')
    formats_to_try = ["%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%B %Y", "%b %Y"]
    for fmt in formats_to_try:
        try: return datetime.strptime(date_text, fmt).strftime("%Y-%m-%d")
        except: continue
    return date_text

def extract_date_from_text(text):
    if not text: return "未知日期"
    
    # 找標準格式 YYYY/MM/DD 或 YYYY-MM-DD
    date_match = re.search(r'([0-9]{4}[/.-][0-9]{2}[/.-][0-9]{2})', text)
    if date_match: return date_match.group(1).replace('/', '-').replace('.', '-')
    
    # 🌟 新增：找美式格式 MM/DD/YYYY (例如 02/25/2026 或 2/5/2026)
    us_date_match = re.search(r'\b([0-9]{1,2})[/.-]([0-9]{1,2})[/.-]([0-9]{4})\b', text)
    if us_date_match:
        m, d, y = us_date_match.groups()
        return f"{y}-{int(m):02d}-{int(d):02d}"
        
    MONTHS = r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    for pat in [rf'({MONTHS}\.?\s+\d{{1,2}},?\s+\d{{4}})', rf'(\d{{1,2}}\s+{MONTHS}\.?\s+\d{{4}})', rf'({MONTHS}\.?\s+\d{{4}})']:
        match = re.search(pat, text, re.IGNORECASE)
        if match: return parse_english_date(match.group(1))
        
    return "未知日期"

def parse_bluematrix_report(url):
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
            },
            timeout=20,
        )
        if resp.status_code != 200:
            return None

        soup = BeautifulSoup(resp.text, 'html.parser')
        date_tag = soup.select_one(".document-info .date")
        topic_tag = soup.select_one(".document-info .topic")
        title_tag = soup.select_one(".document-info .document-title")
        pdf_tag = soup.select_one(
            "#pdf-link a[href*='mime=pdf'], a[href*='mime=pdf'], a[href*='/doc/pdf/'], a[href*='/docs/pdf/']"
        )

        date_str = parse_english_date(date_tag.get_text(" ", strip=True)) if date_tag else "未知日期"
        if date_str == "未知日期":
            # 預測表類報告沒有 .date 欄位，日期只出現在內文 (例如 12/11/2026)
            page_text = soup.get_text(" ", strip=True)
            us_date = re.search(r'\b(\d{1,2})/(\d{1,2})/(\d{4})\b', page_text)
            if us_date:
                m, d, y = us_date.groups()
                date_str = f"{y}-{int(m):02d}-{int(d):02d}"
        if date_str == "未知日期":
            last_modified = resp.headers.get("Last-Modified")
            if last_modified:
                try:
                    date_str = parsedate_to_datetime(last_modified).strftime("%Y-%m-%d")
                except Exception:
                    pass
        topic = clean_title(topic_tag.get_text(" ", strip=True)) if topic_tag else ""
        title = clean_title(title_tag.get_text(" ", strip=True)) if title_tag else ""
        name = " - ".join(part for part in [topic, title] if part) or clean_title(soup.title.get_text(" ", strip=True) if soup.title else "")
        pdf_url = urllib.parse.urljoin(url, pdf_tag["href"]) if pdf_tag else url

        if not name:
            return None
        if date_str != "未知日期":
            # 同系列報告 (例如每週的 Week Ahead) 標題相同，加上日期避免檔名重複
            name = f"{name} ({date_str})"

        is_pdf = any(marker in pdf_url.lower() for marker in ("mime=pdf", "/doc/pdf/", "/docs/pdf/"))
        return {
            "Source": "Wells Fargo (Economics)",
            "Date": date_str,
            "Name": name,
            "Link": pdf_url,
            "Type": "PDF" if is_pdf else "HTML",
        }
    except Exception:
        return None

# ==========================================
# 🕷️ 主爬蟲程式
# ==========================================
BLUEMATRIX_HTML_MARKERS = ("bluematrix.com/docs/html/", "bluematrix.com/links2/doc/html/")
LIST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}


def scrape():
    print("🔍 正在爬取 Wells Fargo (富國銀行) - BlueMatrix 報告連結模式...")
    reports = []
    seen_links = set()
    target_urls = [
        "https://www.wellsfargo.com/cib/insights/economics/",
    ]

    for url in target_urls:
        category = url.strip('/').split('/')[-1].replace('-', ' ').title()
        print(f"  🌐 正在掃描分類: {category}...")
        try:
            resp = requests.get(url, headers=LIST_HEADERS, timeout=30)
        except requests.RequestException as e:
            print(f"    ⚠️ {category} 頁面載入失敗: {e}")
            continue
        if resp.status_code != 200:
            print(f"    ⚠️ {category} 頁面載入失敗 (HTTP {resp.status_code})")
            continue

        soup = BeautifulSoup(resp.text, 'html.parser')
        report_urls = []
        for a in soup.find_all('a', href=True):
            full_url = urllib.parse.urljoin(url, a['href'].strip()).split('#')[0]
            if any(marker in full_url.lower() for marker in BLUEMATRIX_HTML_MARKERS) and full_url not in report_urls:
                report_urls.append(full_url)

        if not report_urls:
            print("    ⚠️ 找不到 BlueMatrix 報告連結，網站結構可能又改了。")
            continue
        print(f"    🎯 找到 {len(report_urls)} 篇報告連結，開始解析...")

        for report_url in report_urls:
            report = parse_bluematrix_report(report_url)
            if not report:
                print(f"    ⚠️ 報告頁解析失敗: {report_url}")
                continue
            if report["Link"] in seen_links:
                continue
            seen_links.add(report["Link"])
            reports.append(report)
            print(f"    📄 [BlueMatrix {report['Type']}] 收錄: [{report['Date']}] {report['Name'][:50]}")

    print(f"  ✅ 總共收錄 {len(reports)} 篇 Wells Fargo 報告")
    return reports

if __name__ == "__main__":
    scrape()
