"""Daily job-posting checker (runs on GitHub Actions).

Reads each source, keeps only postings published on/after SINCE, drops any
posting that mentions 경력직, opens each new posting to read its full text,
and writes the results to data.json (what the web page shows) and
checker/state.json (which postings were already seen).
"""
import asyncio
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data.json"
STATE = ROOT / "checker" / "state.json"

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
NOW_S = NOW.strftime("%Y-%m-%d %H:%M")
TODAY = NOW.strftime("%Y-%m-%d")
SINCE = "2026-12-03"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
HDR = {"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"}

CN = ["중국", "해외", "글로벌", "외국인"]
INTERN_RE = re.compile(r"인턴|\bintern(s|ship|ships)?\b|현장\s*실습", re.I)
EXCLUDE = "경력직"
TG_RE = re.compile(r"중국|\bintern(s|ship|ships)?\b|\btrainee(s)?\b", re.I)

SOURCES = [
    ("saramin", "사람인"),
    ("telegram", "Telegram · KrFinJobPostings"),
    ("kofia", "금융투자협회（经 Telegram）"),
    ("deloitte", "Deloitte 안진"),
    ("pwc", "PwC 삼일"),
    ("ey", "EY 한영"),
    ("kpmg", "KPMG 삼정"),
    ("toss", "토스"),
]
NAME = dict(SOURCES)


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


# Phrases that contain a keyword but say nothing about the job itself.
BOILER = [
    r"해외\s*여행",                                   # 해외여행 결격사유 / 해외여행 지원·시책
    r"해외\s*출국[^.\n]{0,15}결격",
    r"해외\s*(소재\s*)?(4년제\s*)?대학(교|원)?",          # 국내/해외대학 재학생 등
    r"분야의\s*글로벌\s*리더",                         # EY 회사 소개
    r"EY에서는\s*글로벌\s*규모",
    r"글로벌\s*비즈니스\s*품질",                       # Deloitte 회사 소개
    r"글로벌\s*공통\s*기준",
    r"딜로이트\s*글로벌",                              # Deloitte 페이지 하단 법적 고지
    r"해외\s*어학연수\s*혹은\s*유학\s*기간",               # 해외여행 결격사유 설명
    r"해외\s*(워크숍|워크샵|연수|포상|시찰|탐방|견학|프로그램|복지)",  # 복리후생（不是工作内容）
]


def strip_boiler(text):
    for b in BOILER:
        text = re.sub(b, " ", text)
    return text


def found_kw(text, words):
    text = strip_boiler(text)
    return [w for w in words if w in text]


def snippet(text, words, width=36):
    text = strip_boiler(text)
    for w in words:
        i = text.find(w)
        if i < 0:
            m = re.search(re.escape(w), text, re.I)
            i = m.start() if m else -1
        if i >= 0:
            return clean(text[max(0, i - width): i + len(w) + width])[:80]
    return ""


def iso(y, m, d):
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


# ---------------------------------------------------------------- state
def load_json(p, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


state = load_json(STATE, {"seen": {}, "baseline": {}})
data = load_json(DATA, {})
for k in ("matches", "interns", "newgrads", "log"):
    data.setdefault(k, [])

new_matches, new_interns, new_newgrads = [], [], []
status = {}  # id -> (status, note, checked, hits)


def seen(src):
    return state["seen"].setdefault(src, [])


def mark(src, pid):
    s = seen(src)
    if pid not in s:
        s.append(pid)


def is_seen(src, pid):
    return pid in seen(src)


def consider(src, pid, title, text, url, date, rule, *, company="",
             period="", deadline="", track_lists=False, extra_src=None,
             list_text="", list_src=None):
    """Apply the rules to one posting. text = title + full body."""
    full = clean(title + " " + text)
    mark(src, pid)
    if EXCLUDE in full:
        return 0
    hits = 0
    kws = rule(full)
    if kws:
        new_matches.append({
            "source": NAME[extra_src or src], "title": clean(title),
            "company": company, "date": date, "period": period,
            "url": url, "keywords": kws, "snippet": snippet(full, kws),
            "deadline": deadline, "found": NOW_S,
        })
        hits = 1
    if track_lists:
        # 인턴 / 신입 lists: judged by the title and the job-type labels, not by
        # the body (a body saying "인턴 경험 우대" is not an internship).
        lt = clean(title + " " + list_text)
        item = {"source": NAME[list_src or extra_src or src], "title": clean(title),
                "company": company, "date": date, "deadline": deadline,
                "url": url, "found": NOW_S}
        if INTERN_RE.search(lt):
            new_interns.append(dict(item))
        if "신입" in lt:
            new_newgrads.append(dict(item))
    return hits


def rule_newbie_cn(extra=()):
    def r(t):
        if not ("인턴" in t or "신입" in t):
            return []
        return found_kw(t, CN + list(extra))
    return r


def rule_cn(t):
    return found_kw(t, CN)


def rule_tg(t):
    return sorted({m.group(0) for m in TG_RE.finditer(strip_boiler(t))}, key=str.lower)


def get(url, tries=3, **kw):
    last = None
    for n in range(tries):
        try:
            r = requests.get(url, headers=HDR, timeout=(15, 40), **kw)
            r.raise_for_status()
            break
        except Exception as e:
            last = e
            time.sleep(8 * (n + 1))
    else:
        raise last
    r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    return r.text


# ---------------------------------------------------------------- sources
SARAMIN_LIST = ("https://www.saramin.co.kr/zf_user/jobs/list/job-category"
                "?cat_mcls=17&loc_mcd=101000&sort=RD&page_count=100&page={p}")


def saramin_date(txt):
    """Registration date from '29분 전 등록' / '3시간 전 등록' / '2일 전 등록' / '12/02 등록'."""
    m = re.search(r"(\d+)\s*분\s*전\s*등록", txt)
    if m:
        return (NOW - timedelta(minutes=int(m.group(1)))).strftime("%Y-%m-%d")
    m = re.search(r"(\d+)\s*시간\s*전\s*등록", txt)
    if m:
        return (NOW - timedelta(hours=int(m.group(1)))).strftime("%Y-%m-%d")
    m = re.search(r"(\d+)\s*일\s*전\s*등록", txt)
    if m:
        return (NOW - timedelta(days=int(m.group(1)))).strftime("%Y-%m-%d")
    m = re.search(r"(\d{1,2})/(\d{1,2})\s*등록", txt)
    if m:
        y = NOW.year if int(m.group(1)) <= NOW.month else NOW.year - 1
        return iso(y, m.group(1), m.group(2))
    return ""


def saramin_deadline(txt):
    m = re.search(r"~\s*(\d{1,2})\.(\d{1,2})", txt)
    if m:
        y = NOW.year if int(m.group(1)) >= NOW.month else NOW.year + 1
        return iso(y, m.group(1), m.group(2))
    if "오늘마감" in txt:
        return TODAY
    if "내일마감" in txt:
        return (NOW + timedelta(days=1)).strftime("%Y-%m-%d")
    return ""


def saramin_detail(rec):
    """Full posting text from the detail frame; None if it can't be read cleanly."""
    url = f"https://www.saramin.co.kr/zf_user/jobs/relay/view-detail?rec_idx={rec}"
    try:
        s = BeautifulSoup(get(url, tries=2), "html.parser")
    except Exception:
        return None
    for t in s(["script", "style", "noscript", "header", "footer", "nav"]):
        t.decompose()
    body = s.select_one(".user_content") or s.body
    txt = clean(body.get_text(" ")) if body else ""
    if len(txt) < 30 or "로그인 회원가입" in txt:
        return None
    return txt


def run_saramin():
    checked = hits = 0
    no_detail = 0
    for p in range(1, 6):
        s = BeautifulSoup(get(SARAMIN_LIST.format(p=p)), "html.parser")
        items = s.select("div.list_item")
        if not items:
            break
        older = 0
        for it in items:
            a = it.select_one('a[href*="rec_idx"]')
            if not a:
                continue
            rec = re.search(r"rec_idx=(\d+)", a["href"]).group(1)
            txt = clean(it.get_text(" "))
            date = saramin_date(txt)
            if not date or date < SINCE:
                older += 1
                continue
            if is_seen("saramin", rec):
                continue
            title_el = it.select_one(".job_tit a") or a
            title = clean(title_el.get("title") or title_el.get_text(" "))
            comp_el = it.select_one(".company_nm a") or it.select_one(".company_nm")
            company = clean(comp_el.get_text(" ")) if comp_el else ""
            if checked >= 150:
                break
            time.sleep(1.5)
            body = saramin_detail(rec)
            if body is None:
                no_detail += 1
                body = ""
            car = it.select_one(".recruit_info")
            body = body + " " + (clean(car.get_text(" ")) if car else "")
            checked += 1
            hits += consider("saramin", rec, title, body,
                             f"https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx={rec}",
                             date, rule_newbie_cn(["중국어"]), company=company,
                             deadline=saramin_deadline(txt), track_lists=True,
                             list_text=clean(car.get_text(" ")) if car else "")
        if older > len(items) / 2:
            break
    note = f"{no_detail} 条正文打不开，只按列表文字判断" if no_detail else ""
    return checked, hits, note


def tg_messages():
    """Channel posts from SINCE onward (the public page shows ~20 per load)."""
    out, before = [], None
    for _ in range(8):
        url = "https://t.me/s/KrFinJobPostings" + (f"?before={before}" if before else "")
        s = BeautifulSoup(get(url), "html.parser")
        ms = s.select(".tgme_widget_message")
        if not ms:
            break
        out = ms + out
        nums = [int(m.get("data-post", "x/0").split("/")[-1]) for m in ms]
        t = ms[0].select_one("time[datetime]")
        if not t or datetime.fromisoformat(t["datetime"]).astimezone(KST).strftime("%Y-%m-%d") < SINCE:
            break
        before = min(nums)
    return out


def run_telegram():
    checked = hits = 0
    kofia_checked = kofia_hits = 0
    for m in tg_messages():
        post = m.get("data-post", "")
        num = post.split("/")[-1]
        t = m.select_one("time[datetime]")
        if not t:
            continue
        date = datetime.fromisoformat(t["datetime"]).astimezone(KST).strftime("%Y-%m-%d")
        if date < SINCE:
            continue
        box = m.select_one(".tgme_widget_message_text")
        if not box:
            continue
        links = [(clean(a.get_text(" ")), a.get("href", "")) for a in box.select("a")]
        for br in box.select("br"):
            br.replace_with("\n")
        lines = [clean(x) for x in box.get_text("").split("\n") if clean(x)]
        if lines and lines[0].startswith("[광고]"):
            continue
        for i, line in enumerate(lines):
            pid = f"{num}:{i}"
            if is_seen("telegram", pid):
                continue
            url = f"https://t.me/KrFinJobPostings/{num}"
            for lt, href in links:
                if lt and (lt in line or line in lt):
                    url = href
                    break
            company = ""
            mm = re.match(r"\[([^\]]+)\]", line)
            if mm:
                company = mm.group(1)
            checked += 1
            hits += consider("telegram", pid, line, "", url, date, rule_tg,
                             company=company, track_lists=True,
                             list_src="kofia" if "kofia.or.kr" in url else None)
            if "kofia.or.kr" in url:
                kofia_checked += 1
                kofia_hits += consider("kofia", pid, line, "", url, date,
                                       rule_newbie_cn(), company=company)
    status["kofia"] = ("ok", "GitHub 连不上금융투자협회，只能按 Telegram 转发的标题判断",
                       kofia_checked, kofia_hits)
    return checked, hits, ""


MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def run_deloitte():
    base = "https://join.deloitte.co.kr/WiseRecruit2/User/"
    s = BeautifulSoup(get(base + "RecruitList.aspx"), "html.parser")
    checked = hits = 0
    for a in s.select('a[href*="RecruitView"]'):
        rid = re.search(r"ridx=(\d+)", a["href"])
        if not rid:
            continue
        rid = rid.group(1)
        row = a.find_parent(["tr", "li"]) or a.parent
        rt = clean(row.get_text(" "))
        m = re.search(r"Posted ([A-Z][a-z]{2}) (\d{1,2})", rt)
        if not m:
            continue
        mon = MONTHS[m.group(1)]
        y = NOW.year if mon <= NOW.month + 1 else NOW.year - 1
        date = iso(y, mon, m.group(2))
        if date < SINCE or is_seen("deloitte", rid):
            continue
        title = clean(a.get_text(" ")) or rt[:80]
        try:
            ds = BeautifulSoup(get(base + f"RecruitView.aspx?ridx={rid}"), "html.parser")
            for t in ds(["script", "style"]):
                t.decompose()
            body = clean(ds.get_text(" "))
            i = body.find("Posted")
            body = body[i:] if i > 0 else body
        except Exception:
            body = rt
        per = re.search(r"\d{4}-\d{2}-\d{2} ~ \d{4}-\d{2}-\d{2}", rt)
        checked += 1
        hits += consider("deloitte", rid, title, body, base + f"RecruitView.aspx?ridx={rid}",
                         date, rule_cn, company="딜로이트", period=per.group(0) if per else "",
                         deadline=per.group(0)[-10:] if per else "", track_lists=True, list_text=rt)
    return checked, hits, ""


async def page_text(ctx, url, wait=4000):
    p = await ctx.new_page()
    try:
        await p.goto(url, timeout=60000, wait_until="domcontentloaded")
        await p.wait_for_timeout(wait)
        return await p.evaluate("(document.querySelector('main')||document.body).innerText")
    finally:
        await p.close()


async def run_pwc(ctx):
    p = await ctx.new_page()
    await p.goto("https://www.pwc.com/kr/ko/career/experienced.html", timeout=60000,
                 wait_until="domcontentloaded")
    await p.wait_for_timeout(6000)
    rows = await p.evaluate("""[...document.querySelectorAll('a[href*="/career/experienced/r"]')]
        .map(a=>{const tr=a.closest('tr');return [a.href, tr?tr.innerText:a.innerText]})""")
    await p.close()
    checked = hits = 0
    for href, rt in rows:
        m = re.search(r"/r(\d{2})(\d{2})(\d{2})(?:-\d+)?\.html", href)
        if not m:
            continue
        date = iso(2000 + int(m.group(1)), m.group(2), m.group(3))
        pid = href.rsplit("/", 1)[-1]
        if date < SINCE or is_seen("pwc", pid):
            continue
        cells = [clean(c) for c in rt.split("\t")]
        title = cells[0] if cells else pid
        body = await page_text(ctx, href)
        checked += 1
        dl = re.search(r"(\d{4})[.-](\d{1,2})[.-](\d{1,2})", cells[3] if len(cells) > 3 else "")
        hits += consider("pwc", pid, title, body, href, date, rule_cn, company="삼일PwC",
                         period=cells[3] if len(cells) > 3 else "",
                         deadline=iso(*dl.groups()) if dl else "", track_lists=True, list_text=rt)
    if not rows:
        return 0, 0, "列表读不到（可能被网站拦截）"
    return checked, hits, ""


async def run_ey(ctx):
    p = await ctx.new_page()
    await p.goto("https://eycareers-kr.recruiter.co.kr/career/home", timeout=60000,
                 wait_until="domcontentloaded")
    await p.wait_for_timeout(6000)
    items = {}
    for _ in range(8):
        got = await p.evaluate("""[...document.querySelectorAll('a[href*="/career/jobs/"]')]
            .map(a=>[a.getAttribute('href'), a.innerText])""")
        for h, t in got:
            items[h] = t
        nxt = p.locator("button[aria-label*='다음'], button[aria-label*='next' i]")
        try:
            if await nxt.count() and await nxt.first.is_enabled():
                await nxt.first.click()
                await p.wait_for_timeout(2500)
                continue
        except Exception:
            pass
        # numbered pages fallback
        clicked = False
        for n in range(2, 8):
            btn = p.get_by_role("button", name=str(n), exact=True)
            if await btn.count():
                try:
                    await btn.first.click()
                    await p.wait_for_timeout(2500)
                    got = await p.evaluate("""[...document.querySelectorAll('a[href*="/career/jobs/"]')]
                        .map(a=>[a.getAttribute('href'), a.innerText])""")
                    for h, t in got:
                        items[h] = t
                    clicked = True
                except Exception:
                    break
        break
    await p.close()
    checked = hits = 0
    for h, t in items.items():
        jid = h.rstrip("/").split("/")[-1]
        m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})\s*~", t)
        if not m:
            continue
        date = iso(*m.groups())
        if date < SINCE or is_seen("ey", jid):
            continue
        lines = [clean(x) for x in t.split("\n") if clean(x)]
        title = next((x for x in lines if x not in ("접수중", "접수예정", "마감") and not x.startswith("D-")), jid)
        body = await page_text(ctx, "https://eycareers-kr.recruiter.co.kr" + h)
        checked += 1
        hits += consider("ey", jid, title, body, "https://eycareers-kr.recruiter.co.kr" + h,
                         date, rule_cn, company="EY한영", track_lists=True, list_text=t,
                         deadline=(lambda e: iso(*e.groups()) if e else "")(
                             re.search(r"~\s*(\d{4})\.(\d{2})\.(\d{2})", t)))
    if not items:
        return 0, 0, "列表读不到"
    return checked, hits, ""


async def run_kpmg(ctx):
    url = "https://career.kr.kpmg.com/hr/rec/recruit/jobopen/controller/candidate/JobOpen310WebController/init.hr"
    p = await ctx.new_page()
    bodies = []
    p.on("response", lambda r: bodies.append(r) if "search.hr" in r.url else None)
    await p.goto(url, timeout=60000, wait_until="domcontentloaded")
    await p.wait_for_timeout(6000)
    CARD_JS = r"""(()=>{
      const re=/(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})/, dd=/D-(\d+|Day)/;
      const ok=e=>{const t=e.innerText||'';return re.test(t)&&dd.test(t)&&t.length<500};
      const els=[...document.querySelectorAll('li,tr,div,a,dl')].filter(e=>ok(e)&&![...e.children].some(ok));
      return els.map((e,i)=>{e.setAttribute('data-jw',String(i));return [i,e.innerText,e.outerHTML.slice(0,600)]});
    })()"""
    checked = hits = total = 0
    debug_done = False
    for page_no in range(1, 6):
        cards = await p.evaluate(CARD_JS)
        total += len(cards)
        if cards and not debug_done:
            print("KPMG DEBUG card html:", cards[0][2])
            debug_done = True
        for idx, t, _ in cards:
            m = re.search(r"(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})", t)
            date, end = m.group(1), m.group(2)
            lines = [clean(x) for x in t.split("\n") if clean(x)]
            title = next((x for x in lines if not re.match(r"^(D-\d+|D-Day|신입|경력|공채|인턴|지원하기|신입/경력)$", x)
                          and not re.search(r"\d{4}-\d{2}-\d{2}", x)), "")
            pid = f"{title}|{date}"
            if not title or date < SINCE or is_seen("kpmg", pid):
                continue
            body = ""
            try:
                before = p.url
                target = p.locator(f"[data-jw='{idx}']").get_by_text(title, exact=False).first
                try:
                    async with ctx.expect_page(timeout=6000) as newp:
                        await target.click()
                    np = await newp.value
                    await np.wait_for_timeout(3000)
                    body = await np.evaluate("document.body.innerText")
                    await np.close()
                except Exception:
                    await p.wait_for_timeout(3000)
                    body = await p.evaluate("document.body.innerText")
                    if p.url != before:
                        await p.go_back()
                        await p.wait_for_timeout(3000)
                    else:
                        # popup / layer: close it
                        try:
                            await p.keyboard.press("Escape")
                        except Exception:
                            pass
                print("KPMG DETAIL", title[:30], len(body))
            except Exception as e:
                print("KPMG click fail", title[:30], e)
            if body and title not in body:
                body = ""
            checked += 1
            hits += consider("kpmg", pid, title, body or t, url, date, rule_cn,
                             company="삼정KPMG", period=f"{date} ~ {end}", deadline=end,
                             track_lists=True, list_text=t)
        nxt = p.locator("a, button").filter(has_text=re.compile(rf"^\s*{page_no + 1}\s*$"))
        try:
            if await nxt.count():
                await nxt.first.click()
                await p.wait_for_timeout(3000)
                continue
        except Exception:
            pass
        break
    await p.close()
    if not total:
        print("KPMG search.hr responses:", len(bodies))
        for r in bodies[:1]:
            try:
                print("KPMG search body:", (await r.text())[:1500])
            except Exception as e:
                print("KPMG body err", e)
        return 0, 0, "列表读不到"
    return checked, hits, ""


async def run_toss(ctx):
    p = await ctx.new_page()
    await p.goto("https://toss.im/career/jobs", timeout=60000, wait_until="domcontentloaded")
    await p.wait_for_timeout(6000)
    for _ in range(15):
        await p.mouse.wheel(0, 20000)
        await p.wait_for_timeout(600)
    jobs = await p.evaluate("""[...document.querySelectorAll('a[href*="job-detail?job_id="]')]
        .map(a=>[a.getAttribute('href'), a.innerText])""")
    await p.close()
    if not jobs:
        return 0, 0, "列表读不到"
    first = not state["baseline"].get("toss")
    checked = hits = 0
    for h, t in jobs:
        jid = re.search(r"job_id=(\d+)", h).group(1)
        if is_seen("toss", jid):
            continue
        if first:
            mark("toss", jid)
            continue
        url = "https://toss.im" + h if h.startswith("/") else h
        title = clean(t.split("\n")[0])
        body = await page_text(ctx, url)
        checked += 1
        hits += consider("toss", jid, title, body, url, TODAY, rule_cn, company="토스",
                         track_lists=True, list_text=t)
    state["baseline"]["toss"] = True
    note = f"首次运行：现有 {len(jobs)} 个职位记为旧职位" if first else ""
    return checked, hits, note


# ---------------------------------------------------------------- main
def record(src, fn):
    try:
        c, h, note = fn()
        status[src] = ("ok", note, c, h)
    except Exception as e:
        traceback.print_exc()
        status[src] = ("error", f"读取失败：{type(e).__name__}", 0, 0)


async def record_async(src, coro_fn, ctx):
    try:
        c, h, note = await coro_fn(ctx)
        status[src] = ("ok", note, c, h)
    except Exception as e:
        traceback.print_exc()
        status[src] = ("error", f"读取失败：{type(e).__name__}", 0, 0)


async def recheck(ctx):
    """Re-read every stored match and re-apply the current rules (run once after rule changes)."""
    by_name = {v: k for k, v in NAME.items()}
    keep = []
    for m in data["matches"]:
        src = by_name.get(m.get("source"), "")
        title, url = m.get("title", ""), m.get("url", "")
        body = None
        try:
            if src == "saramin":
                rec = re.search(r"rec_idx=(\d+)", url)
                body = saramin_detail(rec.group(1)) if rec else None
                rule = rule_newbie_cn(["중국어"])
                time.sleep(1.5)
            elif src == "deloitte":
                ds = BeautifulSoup(get(url), "html.parser")
                for t in ds(["script", "style"]):
                    t.decompose()
                body = clean(ds.get_text(" "))
                i = body.find("Posted")
                body = body[i:] if i > 0 else body
                rule = rule_cn
            elif src in ("ey", "pwc", "toss"):
                body = await page_text(ctx, url)
                rule = rule_cn
            elif src == "telegram":
                body, rule = "", rule_tg
            elif src == "kofia":
                body, rule = "", rule_newbie_cn()
            else:
                keep.append(m)
                continue
        except Exception as e:
            print("RECHECK fail", title[:30], e)
            body = None
        if body is None:
            keep.append(m)
            continue
        full = clean(title + " " + body)
        kws = [] if EXCLUDE in full else rule(full)
        print("RECHECK", "KEEP" if kws else "DROP", src, title[:40], kws)
        if kws:
            m["keywords"], m["snippet"] = kws, snippet(full, kws)
            keep.append(m)
    data["matches"] = keep


async def main():
    record("saramin", run_saramin)
    record("telegram", run_telegram)
    if "kofia" not in status:
        status["kofia"] = ("error", "依赖 Telegram，Telegram 读取失败", 0, 0)
    record("deloitte", run_deloitte)
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        ctx = await b.new_context(user_agent=UA, locale="ko-KR")
        for src, fn in (("pwc", run_pwc), ("ey", run_ey), ("kpmg", run_kpmg), ("toss", run_toss)):
            await record_async(src, fn, ctx)
        if os.environ.get("RECHECK") == "1":
            await recheck(ctx)
        await b.close()

    def merge(old, new):
        urls = {x.get("url") + "|" + x.get("title", "") for x in old}
        for x in new:
            k = x["url"] + "|" + x["title"]
            if k not in urls:
                old.append(x)
                urls.add(k)
        return old

    data["matches"] = merge(data["matches"], new_matches)
    data["interns"] = [x for x in merge(data["interns"], new_interns)
                       if not x.get("deadline") or x["deadline"] >= TODAY]
    data["newgrads"] = [x for x in merge(data["newgrads"], new_newgrads)
                        if not x.get("deadline") or x["deadline"] >= TODAY]
    data["lastChecked"] = NOW_S
    data["since"] = SINCE
    srcs = []
    for sid, name in SOURCES:
        st, note, c, h = status.get(sid, ("error", "没有运行", 0, 0))
        srcs.append({"id": sid, "name": name, "status": st, "note": note})
        data["log"].append({"time": NOW_S, "source": name, "checked": c, "hits": h,
                            "status": st, "note": note or ("正常" if st == "ok" else "失败")})
    srcs.append({"id": "naver", "name": "네이버 카페", "status": "error",
                 "note": "需要登录，GitHub 上无法读取"})
    data["sources"] = srcs
    data["log"] = data["log"][-150:]
    for k in state["seen"]:
        state["seen"][k] = state["seen"][k][-800:]

    DATA.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in status.items()}, ensure_ascii=False))
    print("new matches", len(new_matches), "interns", len(new_interns), "newgrads", len(new_newgrads))


if __name__ == "__main__":
    asyncio.run(main())
