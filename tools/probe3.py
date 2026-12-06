import json, re, requests
from bs4 import BeautifulSoup
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
H={"User-Agent":UA,"Accept-Language":"ko-KR,ko;q=0.9,en;q=0.8"}
T={
 "cnbc_world_rss":"https://www.cnbc.com/id/100727362/device/rss/rss.html",
 "cnbc_top_rss":"https://www.cnbc.com/id/100003114/device/rss/rss.html",
 "cnbc_world_page":"https://www.cnbc.com/world/?region=world",
 "wsj_world_rss":"https://feeds.a.dj.com/rss/RSSWorldNews.xml",
 "wsj_markets_rss":"https://feeds.a.dj.com/rss/RSSMarketsMain.xml",
 "wsj_home":"https://www.wsj.com/",
 "thebell_m":"https://m.thebell.co.kr/m/",
 "thebell_www":"https://www.thebell.co.kr/free/content/Article.asp",
 "thebell_rss":"https://www.thebell.co.kr/free/content/rss.asp",
 "yna_economy":"https://www.yna.co.kr/rss/economy.xml",
 "yna_market":"https://www.yna.co.kr/rss/market.xml",
 "hankyung_economy":"https://www.hankyung.com/feed/economy",
 "hankyung_finance":"https://www.hankyung.com/feed/finance",
 "mk_economy":"https://www.mk.co.kr/rss/30100041/",
 "mk_stock":"https://www.mk.co.kr/rss/50200011/",
 "mt_rss":"https://rss.mt.co.kr/mt_news.xml",
 "edaily_rss":"http://rss.edaily.co.kr/edaily_news.xml",
}
out={}
for k,u in T.items():
    r={"url":u}
    try:
        x=requests.get(u,headers=H,timeout=30)
        r["status"]=x.status_code;r["len"]=len(x.content);r["ctype"]=x.headers.get("content-type","")
        x.encoding=x.apparent_encoding if (x.encoding or '').lower() in ('iso-8859-1','') else x.encoding
        t=x.text
        if "<rss" in t[:500] or "<feed" in t[:500] or "<?xml" in t[:100]:
            s=BeautifulSoup(t,"xml");its=s.find_all(["item","entry"])
            r["items"]=[[ (i.title.get_text(strip=True) if i.title else ""), (i.find("pubDate") or i.find("updated") or i.find("dc:date") or i.find("date")).get_text(strip=True) if (i.find("pubDate") or i.find("updated") or i.find("date")) else "", (i.link.get_text(strip=True) or i.link.get("href","")) if i.link else ""] for i in its[:4]]
            r["n"]=len(its)
            r["has_desc"]=bool(its and (its[0].find("description") or its[0].find("summary")))
        else:
            s=BeautifulSoup(t,"html.parser")
            r["title"]=s.title.get_text(strip=True) if s.title else ""
            r["links"]=[[a.get_text(" ",strip=True)[:70],a.get("href")] for a in s.select("a[href]") if len(a.get_text(strip=True))>15][:12]
    except Exception as e:
        r["error"]=str(e)[:200]
    out[k]=r
# translation test
for name,txt,sl in [("gt_en","Fed holds rates steady as inflation cools","en"),("gt_ko","코스피, 외국인 매수에 2600선 회복","ko")]:
    try:
        x=requests.get("https://translate.googleapis.com/translate_a/single",params={"client":"gtx","sl":sl,"tl":"zh-CN","dt":"t","q":txt},headers=H,timeout=20)
        out[name]={"status":x.status_code,"text":"".join(p[0] for p in x.json()[0])}
    except Exception as e:
        out[name]={"error":str(e)[:200]}
json.dump(out,open("out/probe3.json","w"),ensure_ascii=False,indent=1)
