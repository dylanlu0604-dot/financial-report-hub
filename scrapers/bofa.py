import re
import time
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import requests
from datetime import datetime

def clean_text(text):
    return re.sub(r'\s+', ' ', text).strip() if text else ""

def parse_month_date(text):
    match = re.search(
        r'\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{4})\b',
        text or "",
        re.IGNORECASE
    )
    if not match:
        return None

    month_str = match.group(1)[:3].title()
    year_str = match.group(2)
    try:
        return datetime.strptime(f"{month_str} {year_str}", "%b %Y").strftime("%Y-%m-01")
    except ValueError:
        return None

def strip_leading_month(text):
    return re.sub(
        r'^(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}\s*',
        '',
        text or "",
        flags=re.IGNORECASE
    ).strip()

def parse_article_date(soup):
    meta_selectors = [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"name": "date"}),
        ("meta", {"name": "publishdate"}),
        ("meta", {"name": "pubdate"}),
    ]
    for tag_name, attrs in meta_selectors:
        tag = soup.find(tag_name, attrs=attrs)
        if tag and tag.get("content"):
            parsed = parse_month_date(tag["content"])
            if parsed:
                return parsed

    time_tag = soup.find("time")
    if time_tag:
        parsed = parse_month_date(time_tag.get("datetime") or time_tag.get_text(" ", strip=True))
        if parsed:
            return parsed

    for selector in [".date", ".publish-date", ".article-date", ".cmp-contentfragment__element-value"]:
        node = soup.select_one(selector)
        if node:
            parsed = parse_month_date(node.get_text(" ", strip=True))
            if parsed:
                return parsed

    return parse_month_date(soup.get_text(" ", strip=True))

REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}


RETRY_DELAYS = (15, 45)  # 偶爾會暫時回 403 / 5xx，等一下再試通常就恢復
RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}


def fetch_soup(session, url, timeout=30):
    # 網站防火牆會擋無頭瀏覽器 (403 Access Denied)，一般 HTTP 請求則可正常取得。
    last_error = None
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            resp = session.get(url, headers=REQUEST_HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return BeautifulSoup(resp.text, 'html.parser')
            last_error = RuntimeError(f"HTTP {resp.status_code}")
            if resp.status_code not in RETRYABLE_STATUS:
                break
        except requests.exceptions.RequestException as e:
            last_error = e
        if attempt < len(RETRY_DELAYS):
            delay = RETRY_DELAYS[attempt]
            print(f"    ⏳ {url.rsplit('/', 1)[-1]} 暫時無法讀取（{last_error}），{delay} 秒後重試...")
            time.sleep(delay)
    raise last_error


def scrape():
    print("🔍 正在爬取 Bank of America (美國銀行) - 🎯 年月精準解析與名額限制模式...")
    reports = []
    seen_article_links = set()
    seen_pdf_links = set()
    base_url = "https://institute.bankofamerica.com"

    target_urls = [
        "https://institute.bankofamerica.com/economic-insights.html",
        "https://institute.bankofamerica.com/sustainability.html",
        "https://institute.bankofamerica.com/transformation.html",
        "https://institute.bankofamerica.com/on-the-move.html"
    ]

    exclude_keywords = ['careers', 'privacy', 'subscribe', 'form crs', 'businesses & institutions', 'small business check', 'research distribution', 'daily insights', 'institute insights']

    session = requests.Session()
    valid_articles = []

    # ==========================================
    # 第一階段：掃描 4 個主分類頁，收集文章連結與【日期解析】
    # ==========================================
    for url in target_urls:
        print(f"  📂 正在掃描主頁面: {url.split('/')[-1]}")
        try:
            soup = fetch_soup(session, url)
        except Exception as e:
            print(f"  ⚠️ 主分類頁面載入異常: {e}")
            continue

        # 文章網址位於分類資料夾底下，例如 /economic-insights/spending-abroad.html
        section_prefix = urljoin(base_url, "/" + url.split('/')[-1].replace('.html', '') + "/")
        category_count = 0
        for a in soup.find_all('a', href=True):
            if category_count >= 10:
                break

            full_url = urljoin(base_url, a.get('href', '')).split('#')[0]
            if not full_url.startswith(section_prefix) or not full_url.endswith('.html'):
                continue

            raw_title = clean_text(a.get_text(separator=' '))
            if any(kw in raw_title.lower() for kw in exclude_keywords):
                continue
            if full_url in seen_article_links or len(raw_title) <= 5:
                continue

            # 先從列表卡片抓月份；部分系列入口沒有月份，稍後進內頁補抓。
            report_date = parse_month_date(raw_title)
            # 卡片內有標題 (h2~h4) 時只取標題，不要把摘要文字也當成報告名稱
            headline = a.find(['h2', 'h3', 'h4'])
            clean_title = clean_text(headline.get_text(' ')) if headline else strip_leading_month(raw_title)
            valid_articles.append((clean_title, full_url, report_date))
            seen_article_links.add(full_url)
            category_count += 1

    print(f"  👉 共收集到 {len(valid_articles)} 篇潛在文章，準備進入挖掘 PDF...")

    # ==========================================
    # 第二階段：點進每一篇文章，尋找 PDF 載點
    # ==========================================
    for title, article_url, report_date in valid_articles:
        print(f"    🕵️ 正在進入內頁: {title[:20]}... (解析日期: {report_date})")
        try:
            article_soup = fetch_soup(session, article_url, timeout=20)
        except Exception as e:
            print(f"      ❌ 進入文章失敗: {str(e)[:30]}")
            continue

        if not report_date:
            report_date = parse_article_date(article_soup) or "未知日期"

        pdf_href = None
        for a_tag in article_soup.find_all('a', href=True):
            href_val = a_tag.get('href', '')
            if href_val.lower().split('?')[0].endswith('.pdf'):
                pdf_href = href_val
                break

        if not pdf_href:
            print("      ⚠️ 此文章沒有 PDF 連結，跳過。")
            continue

        full_pdf_url = urljoin(base_url, pdf_href)
        if full_pdf_url in seen_pdf_links:
            print("      ↩️ PDF 已收錄過，跳過重複項目。")
            continue

        seen_pdf_links.add(full_pdf_url)
        reports.append({
            "Source": "Bank of America",
            "Date": report_date,
            "Name": title,
            "Link": full_pdf_url,
            "Type": "PDF"
        })
        print("      ✅ 成功挖出實體 PDF！")

    print(f"  ✅ 美國銀行最終成功收錄 {len(reports)} 篇【真實 PDF 報告】")
    return reports

if __name__ == "__main__":
    scrape()
