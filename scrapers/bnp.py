import re
import urllib.parse
from datetime import datetime

import requests
from bs4 import BeautifulSoup

# ==========================================
# BNP Paribas Economic Research
# 網站改版後 RSS 只回傳空的 <channel>，文章也不再提供 PDF。
# 改成從首頁與「全部地區」列表收集文章連結，回傳網頁型報告，
# 由 main.py 的「網頁轉 PDF」流程存成 PDF。
# ==========================================
BASE_URL = "https://economic-research.bnpparibas.com"
LIST_URLS = (
    f"{BASE_URL}/en",
    f"{BASE_URL}/en/zone/all",
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_ARTICLES = 30
# 影音內容沒有可轉印的文字
SKIP_SLUG_KEYWORDS = ("podcast", "ecotv", "video")


def clean_text(text):
    return re.sub(r"\s+", " ", text).strip() if text else ""


def collect_article_urls(session):
    urls = []
    for list_url in LIST_URLS:
        try:
            resp = session.get(list_url, headers=HEADERS, timeout=30)
        except requests.RequestException as e:
            print(f"  ⚠️ 列表頁載入失敗: {list_url} ({str(e)[:40]})")
            continue
        if resp.status_code != 200:
            print(f"  ⚠️ 列表頁載入失敗: {list_url} (HTTP {resp.status_code})")
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.find_all("a", href=True):
            full_url = urllib.parse.urljoin(BASE_URL, a["href"]).split("#")[0].split("?")[0]
            path = urllib.parse.urlparse(full_url).path
            if not path.lower().startswith("/en/articles/"):
                continue
            # 同一篇文章有 /en/articles/ 與 /en/Articles/ 兩種寫法，統一成小寫路徑比對
            normalized = BASE_URL + path.replace("/en/Articles/", "/en/articles/")
            if any(keyword in path.lower() for keyword in SKIP_SLUG_KEYWORDS):
                continue
            if normalized not in urls:
                urls.append(normalized)
    return urls


def parse_article(session, url):
    resp = session.get(url, headers=HEADERS, timeout=30)
    if resp.status_code != 200:
        return None
    soup = BeautifulSoup(resp.text, "html.parser")

    title_tag = soup.find("meta", property="og:title")
    title = clean_text(title_tag["content"]) if title_tag and title_tag.get("content") else ""
    if not title and soup.find("h1"):
        title = clean_text(soup.find("h1").get_text(" "))
    if not title:
        return None

    date_str = None
    published = soup.find("meta", property="og:article:published_time")
    if published and published.get("content"):
        date_str = published["content"][:10]
    if not date_str:
        time_tag = soup.select_one(".article-header-date time[datetime], time[datetime]")
        if time_tag:
            date_str = time_tag["datetime"][:10]
    try:
        datetime.strptime(date_str or "", "%Y-%m-%d")
    except ValueError:
        date_str = "未知日期"

    return title, date_str


def scrape():
    print("🔍 正在爬取 BNP Paribas (法國巴黎銀行) - 文章列表 + 網頁轉 PDF 模式...")
    reports = []
    session = requests.Session()

    article_urls = collect_article_urls(session)
    if not article_urls:
        print("  ⚠️ 找不到任何文章連結，網站結構可能又改了。")
    else:
        print(f"  🎯 找到 {len(article_urls)} 篇文章，取前 {min(len(article_urls), MAX_ARTICLES)} 篇解析...")

    for url in article_urls[:MAX_ARTICLES]:
        try:
            parsed = parse_article(session, url)
        except requests.RequestException as e:
            print(f"    ⚠️ 文章載入失敗: {str(e)[:40]}")
            continue
        if not parsed:
            print(f"    ⚠️ 文章解析失敗: {url}")
            continue

        title, date_str = parsed
        reports.append({
            "Source": "BNP Paribas",
            "Date": date_str,
            "Name": f"{title} ({date_str})",
            "Link": url,
            "Type": "HTML",  # main.py 會把網頁轉成 PDF
        })
        print(f"    🌐 收錄: [{date_str}] {title[:50]}")

    print(f"  ✅ 任務結束：總共收錄 {len(reports)} 篇 BNP Paribas 報告")
    return reports


if __name__ == "__main__":
    scrape()
