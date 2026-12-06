import json, time, requests
from bs4 import BeautifulSoup
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
H={"User-Agent":UA,"Accept-Language":"en-US,en;q=0.9"}
T={
 "bbc_business":"https://feeds.bbci.co.uk/news/business/rss.xml",
 "nikkei_asia":"https://asia.nikkei.com/rss/feed/nar",
 "guardian_business":"https://www.theguardian.com/business/rss",
 "cnbc_asia":"https://www.cnbc.com/id/19832390/device/rss/rss.html",
 "cnbc_finance":"https://www.cnbc.com/id/10000664/device/rss/rss.html",
 "gnews_reuters":"https://news.google.com/rss/search?q=site:reuters.com+business&hl=en-US&gl=US&ceid=US:en",
 "ft_rss":"https://www.ft.com/rss/home",
 "economist_finance":"https://www.economist.com/finance-and-economics/rss.xml",
 "yahoo_fin":"https://finance.yahoo.com/news/rssindex",
}
out={}
for k,u in T.items():
    r={}
    try:
        x=requests.get(u,headers=H,timeout=30);r["status"]=x.status_code
        s=BeautifulSoup(x.content,"xml");its=s.find_all(["item","entry"]);r["n"]=len(its)
        r["items"]=[[i.title.get_text(strip=True) if i.title else "",(i.find("pubDate") or i.find("updated") or i.find("published")).get_text(strip=True) if (i.find("pubDate") or i.find("updated") or i.find("published")) else ""] for i in its[:3]]
    except Exception as e: r["error"]=str(e)[:150]
    out[k]=r
ko="코스피, 외국인 매수에 2600선 회복\n한국은행, 기준금리 동결…물가 둔화 확인"
tests={
 "gtx_ko":("https://translate.googleapis.com/translate_a/single",{"client":"gtx","sl":"ko","tl":"zh-CN","dt":"t","q":ko}),
 "gtx_auto":("https://translate.googleapis.com/translate_a/single",{"client":"gtx","sl":"auto","tl":"zh-CN","dt":"t","q":ko}),
 "gtx_tgc":("https://translate.google.com/translate_a/single",{"client":"gtx","sl":"ko","tl":"zh-CN","dt":"t","q":ko}),
 "dict_ext":("https://clients5.google.com/translate_a/t",{"client":"dict-chrome-ex","sl":"ko","tl":"zh-CN","q":ko}),
 "gtx_en":("https://translate.googleapis.com/translate_a/single",{"client":"gtx","sl":"en","tl":"zh-CN","dt":"t","q":"Fed holds rates steady\nOil prices jump on supply fears"}),
}
for k,(u,p) in tests.items():
    time.sleep(2)
    try:
        x=requests.get(u,params=p,headers=H,timeout=20)
        out[k]={"status":x.status_code,"body":x.text[:300]}
    except Exception as e: out[k]={"error":str(e)[:150]}
json.dump(out,open("out/probe3.json","w"),ensure_ascii=False,indent=1)
