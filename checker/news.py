"""Collect economy / finance news and translate titles + summaries to Chinese.

Runs on GitHub Actions, writes news/data.json for the news page.
Translation uses Google's free web endpoint (no account). If it fails, the
original text is kept and the next run tries again.
"""
import html
import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "news" / "data.json"
KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
KEEP_DAYS = 7
MAX_ITEMS = 1500

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
HDR = {"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"}

# id, name, region, language, kind, urls
SOURCES = [
    ("cnbc", "CNBC", "intl", "en", "rss", [
        "https://www.cnbc.com/id/100727362/device/rss/rss.html",   # World
        "https://www.cnbc.com/id/10000664/device/rss/rss.html",    # Finance
    ]),
    ("bbc", "BBC 商业", "intl", "en", "rss", [
        "https://feeds.bbci.co.uk/news/business/rss.xml",
    ]),
    ("reuters", "Reuters", "intl", "en", "gnews", [
        "https://news.google.com/rss/search?q=site:reuters.com/business+OR+site:reuters.com/markets"
        "&hl=en-US&gl=US&ceid=US:en",
    ]),
    ("yna", "연합뉴스", "kr", "ko", "rss", [
        "https://www.yna.co.kr/rss/economy.xml",
        "https://www.yna.co.kr/rss/market.xml",
    ]),
    ("mk", "매일경제", "kr", "ko", "rss", [
        "https://www.mk.co.kr/rss/30100041/",   # 경제
        "https://www.mk.co.kr/rss/50200011/",   # 증권
    ]),
    ("thebell", "thebell", "kr", "ko", "thebell", [
        "https://m.thebell.co.kr/m/",
    ]),
]


def clean(s):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def get(url, tries=3):
    last = None
    for n in range(tries):
        try:
            r = requests.get(url, headers=HDR, timeout=(15, 40))
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            time.sleep(5 * (n + 1))
    raise last


def to_kst(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(KST)


def read_rss(url, gnews=False):
    s = BeautifulSoup(get(url).content, "xml")
    out = []
    for it in s.find_all(["item", "entry"]):
        title = clean(it.title.get_text() if it.title else "")
        link = it.link.get_text(strip=True) if it.link else ""
        if not link and it.link is not None:
            link = it.link.get("href", "")
        d = it.find("pubDate") or it.find("published") or it.find("updated") or it.find("date")
        when = to_kst(d.get_text(strip=True) if d else "")
        desc = it.find("description") or it.find("summary")
        summary = "" if gnews else clean(desc.get_text() if desc else "")
        if gnews:
            title = re.sub(r"\s+-\s+Reuters\s*$", "", title)
        if title and link:
            out.append({"title": title, "url": link, "time": when, "summary": summary[:300]})
    return out


def read_thebell(url):
    s = BeautifulSoup(get(url).content, "html.parser")
    out, seen = [], set()
    for a in s.select('a[href*="newsview.asp"]'):
        href = a.get("href", "")
        full = requests.compat.urljoin(url, href)
        m = re.search(r"newskey=(\d+)", href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        txt = clean(a.get_text(" "))
        dm = re.search(r"(\d{2})\.(\d{2})\.(\d{2})\s+(\d{1,2}):(\d{2})", txt)
        when = None
        if dm:
            y, mo, d, h, mi = map(int, dm.groups())
            when = datetime(2000 + y, mo, d, h, mi, tzinfo=KST)
            txt = txt[:dm.start()].strip()
        if txt:
            out.append({"title": txt, "url": full, "time": when, "summary": ""})
    return out


# ---------------------------------------------------------------- translation
def _gtx(text, sl):
    """One call to Google's free endpoint; returns translated text or None."""
    for url, params, parse in (
        ("https://translate.googleapis.com/translate_a/single",
         {"client": "gtx", "sl": sl, "tl": "zh-CN", "dt": "t", "q": text},
         lambda j: "".join(p[0] for p in j[0] if p and p[0])),
        ("https://clients5.google.com/translate_a/t",
         {"client": "dict-chrome-ex", "sl": sl, "tl": "zh-CN", "q": text},
         lambda j: j[0] if isinstance(j[0], str) else j[0][0]),
    ):
        for n in range(2):
            try:
                r = requests.get(url, params=params, headers=HDR, timeout=20)
                if r.status_code == 200:
                    return parse(r.json())
            except Exception:
                pass
            time.sleep(3 * (n + 1))
    return None


def translate_many(texts, sl):
    """Translate a list of one-line strings, batching them with newlines."""
    res = [None] * len(texts)
    batch, idx, size = [], [], 0

    def flush():
        nonlocal batch, idx, size
        if not batch:
            return
        t = _gtx("\n".join(batch), sl)
        parts = t.split("\n") if t else []
        if t and len(parts) == len(batch):
            for i, p in zip(idx, parts):
                res[i] = p.strip()
        else:  # mismatch: fall back to one by one
            for i, b in zip(idx, batch):
                one = _gtx(b, sl)
                res[i] = one.strip() if one else None
                time.sleep(0.8)
        batch, idx, size = [], [], 0
        time.sleep(1.2)

    for i, t in enumerate(texts):
        t = re.sub(r"\s+", " ", t or "").strip()
        if not t:
            res[i] = ""
            continue
        if size + len(t) > 1500:
            flush()
        batch.append(t)
        idx.append(i)
        size += len(t) + 1
    flush()
    return res


# ---------------------------------------------------------------- main
def main():
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    items = {x["url"]: x for x in old.get("items", [])}
    status = []
    cutoff = NOW - timedelta(days=KEEP_DAYS)

    for sid, name, region, lang, kind, urls in SOURCES:
        got, err = 0, ""
        for u in urls:
            try:
                rows = (read_rss(u, gnews=(kind == "gnews")) if kind in ("rss", "gnews")
                        else read_thebell(u))
            except Exception as e:
                err = f"读取失败：{type(e).__name__}"
                continue
            for r in rows:
                when = r["time"] or NOW
                if when < cutoff or r["url"] in items:
                    continue
                items[r["url"]] = {
                    "src": sid, "name": name, "region": region, "lang": lang,
                    "title": r["title"], "summary": r["summary"], "url": r["url"],
                    "time": when.strftime("%Y-%m-%d %H:%M"),
                    "title_zh": "", "summary_zh": "",
                    "added": NOW.strftime("%Y-%m-%d %H:%M"),
                }
                got += 1
        status.append({"src": sid, "name": name, "new": got,
                       "status": "error" if err and not got else "ok", "note": err})

    # drop old, keep newest
    keep = [x for x in items.values() if x["time"] >= cutoff.strftime("%Y-%m-%d %H:%M")]
    keep.sort(key=lambda x: x["time"], reverse=True)
    keep = keep[:MAX_ITEMS]

    # translate whatever is still untranslated (max ~250 items a run)
    failed = 0
    for lang in ("en", "ko"):
        todo = [x for x in keep if x["lang"] == lang and not x.get("title_zh")][:300]
        if not todo:
            continue
        titles = translate_many([x["title"] for x in todo], lang)
        sums = translate_many([x["summary"][:220] for x in todo], lang)
        for x, t, s in zip(todo, titles, sums):
            if t:
                x["title_zh"] = t
            else:
                failed += 1
            if s:
                x["summary_zh"] = s

    data = {
        "updated": NOW.strftime("%Y-%m-%d %H:%M"),
        "items": keep,
        "sources": status,
        "untranslated": sum(1 for x in keep if not x.get("title_zh")),
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(status, ensure_ascii=False))
    print("items", len(keep), "untranslated", data["untranslated"], "failed this run", failed)


if __name__ == "__main__":
    main()
