import json, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# 기관을 추가하려면 여기에 한 줄 추가 (게시글 링크에 idx=숫자 가 있는 게시판)
SITES = [
    {"name": "강원특별자치도청소년상담복지센터",
     "url": "https://www.gycc.org/news/recruitment.php"},
    {"name": "강릉시청소년상담복지센터",
     "url": "https://www.gn1388.or.kr/contents.asp?page=128"},
    # 센터 홈페이지는 자동 접근을 막고 있어 원주시청 채용 게시판에서 골라옴
    {"name": "원주시청소년상담복지센터", "type": "wonju",
     "only": ["원주시청소년상담복지센터", "원주시학교밖청소년지원센터"],
     "url": "https://www.wonju.go.kr/www/selectBbsNttList.do?bbsNo=161&key=313&pageUnit=50&searchCnd=all"},
    {"name": "한국청소년상담복지개발원", "type": "kyci",
     "url": "https://www.kyci.or.kr/boardManagement/board_recruitment.asp"},
]
INCLUDE = ["채용", "모집"]          # 제목에 하나라도 있어야 함
EXCLUDE = ["합격", "결과"]          # 있으면 제외
DATA = Path("jobs.json")
KST = timezone(timedelta(hours=9))


OPEN_DAYS = 30   # 개발원은 목록에 마감일이 없어 등록 후 30일이 지나면 마감으로 봄


def parse_kyci(html, site):
    posts = {}
    for row in BeautifulSoup(html, "html.parser").find_all("tr"):
        date = re.search(r"(\d{4})-(\d{2})-(\d{2})", row.get_text(" "))
        title = next((t for a in row.find_all("a")
                      if (t := " ".join(a.get_text(" ").split()))), "")
        if not date or not title:
            continue
        day = datetime(*map(int, date.groups()))
        posts[f'{site["name"]}:{date[0]}:{title}'] = {
            "site": site["name"], "title": title,
            "link": site["url"],   # 상세 주소를 알 수 없어 목록으로 연결
            "date": day.strftime("%Y.%m.%d"), "deadline": "", "closed": False,
            "expires": (day + timedelta(days=OPEN_DAYS)).strftime("%Y.%m.%d"),
        }
    return posts


def parse_wonju(html, site):
    posts = {}
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        m = re.search(r"nttNo=(\d+)", a["href"])
        row = a.find_parent("tr")
        date = row and re.search(r"(\d{4})\.(\d{2})\.(\d{2})", row.get_text(" "))
        if not m or not date:
            continue
        day = datetime(*map(int, date.groups()))
        posts[f'{site["name"]}:{m[1]}'] = {
            "site": site["name"], "title": " ".join(a.get_text(" ").split()),
            "link": urljoin(site["url"], a["href"]), "date": date[0],
            "deadline": "", "closed": False,
            "expires": (day + timedelta(days=OPEN_DAYS)).strftime("%Y.%m.%d"),
        }
    return posts


def add_deadline(post):
    """상세 글의 '접수마감일'을 읽음. 못 찾으면 등록 후 OPEN_DAYS 기준"""
    r = requests.get(post["link"], timeout=30,
                     headers={"User-Agent": "Mozilla/5.0 (job-alert)"})
    r.raise_for_status()
    text = " ".join(BeautifulSoup(r.content, "html.parser").get_text(" ").split())
    m = re.search(r"접수\s*마감일?(.{0,45})", text)
    dates = re.findall(r"(\d{4})\s*[년.]\s*(\d{1,2})\s*[월.]\s*(\d{1,2})", m[1]) if m else []
    if dates:
        y, mo, d = map(int, dates[-1])
        post.update(deadline=f"{y}.{mo:02}.{d:02}", expires="")


def parse(html, site):
    if site.get("type") == "wonju":
        return parse_wonju(html, site)
    if site.get("type") == "kyci":
        return parse_kyci(html, site)
    posts = {}
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        m = re.search(r"[?&]idx=(\d+)", a["href"], re.I)
        row = a.find_parent("tr")
        if not m or row is None:
            continue
        title = " ".join((a.get("title") or a.get_text(" ")).split())
        dates = re.findall(r"\d{4}\.\d{2}\.\d{2}", row.get_text(" "))
        posts[f'{site["name"]}:{m.group(1)}'] = {
            "site": site["name"],
            "title": title,
            "link": urljoin(site["url"], a["href"]),
            "date": dates[-1] if dates else "",
            # 접수시작, 접수마감, 등록일 순서인 게시판만 마감일을 읽음
            "closed": "채용마감" in row.get_text(" "),
            "deadline": dates[-2] if len(dates) >= 3 and dates[-2] > "2000" else "",
        }
    return posts


def round_key(title):
    """'(상담복지) 2026-02 ...' -> ('상담복지', 2026, 2)"""
    m = re.search(r"\((상담복지|꿈드림)\)\s*(\d{4})-(\d+)", title)
    return (m[1], int(m[2]), int(m[3])) if m else None


def is_open(j):
    today = datetime.now(KST).strftime("%Y.%m.%d")
    return not j.get("closed") and not (j.get("expires") and j["expires"] < today) and not (j.get("deadline") and j["deadline"] < today)


def mark_closed(posts):
    # 같은 회차의 합격자 발표가 뒤에 올라왔으면 접수 마감으로 봄
    results = [p for p in posts.values() if "합격" in p["title"]]
    for p in posts.values():
        key = round_key(p["title"])
        if key and any(round_key(r["title"]) == key and r["date"] >= p["date"]
                       for r in results):
            p["closed"] = True


def fetch(site):
    r = requests.get(site["url"], timeout=30,
                     headers={"User-Agent": "Mozilla/5.0 (job-alert)"})
    r.raise_for_status()
    posts = parse(r.content, site)
    if not posts:
        raise RuntimeError("게시글을 하나도 못 읽음 (사이트 구조 변경 또는 차단 가능성)")
    if site.get("only"):   # 시청 게시판에서 해당 센터 글만 (없으면 빈 목록이 정상)
        posts = {k: v for k, v in posts.items()
                 if any(w in v["title"] for w in site["only"])}
        for p in posts.values():
            add_deadline(p)
    mark_closed(posts)
    return {k: v for k, v in posts.items()
            if any(w in v["title"] for w in INCLUDE)
            and not any(w in v["title"] for w in EXCLUDE)}


def write_html(jobs, errors=()):
    items = sorted(jobs.values(), key=lambda j: j["date"], reverse=True)
    data = json.dumps(items, ensure_ascii=False).replace("<", "\\u003c")
    page = Path(__file__).with_name("template.html").read_text(encoding="utf-8")
    page = page.replace("__UPDATED__", datetime.now(KST).strftime("%Y-%m-%d %H:%M"))
    failed = json.dumps(list(errors), ensure_ascii=False).replace("<", "\\u003c")
    page = page.replace("__ERRORS__", failed)
    Path("index.html").write_text(page.replace("__JOBS__", data), encoding="utf-8")


def save(jobs, errors=()):
    write_html(jobs, errors)
    DATA.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 접수 중인 채용 공고", ""]
    for j in sorted(filter(is_open, jobs.values()), key=lambda j: j["date"], reverse=True):
        lines.append(f'- {j["date"]} | {j["site"]} | [{j["title"]}]({j["link"]})')
    Path("jobs.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    dry = "--dry-run" in sys.argv
    jobs = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else {}
    found, errors = {}, []
    for site in SITES:
        for attempt in range(3):   # 일시적인 접속 오류는 두 번 더 시도
            try:
                found.update(fetch(site))
                break
            except Exception as e:
                if attempt == 2:
                    errors.append(f'{site["name"]}: {e}')
                else:
                    time.sleep(10)

    new = {k: v for k, v in found.items() if k not in jobs}
    stamp = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    for k, v in found.items():
        jobs[k] = {**v, "found_at": jobs.get(k, {}).get("found_at", stamp)}

    if dry:
        for j in filter(is_open, new.values()):
            print(j["date"], j["site"], j["title"], j["link"])
    else:
        save(jobs, errors)

    print(f"새 공고 {len(new)}건, 오류 {len(errors)}건")
    if errors:
        sys.exit("\n".join(errors))


if __name__ == "__main__":
    main()
