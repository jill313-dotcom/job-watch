import json, sys, asyncio, re
from playwright.async_api import async_playwright
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TARGETS={
 "ey":"https://eycareers-kr.recruiter.co.kr/career/home",
 "kpmg":"https://career.kr.kpmg.com/hr/rec/recruit/jobopen/controller/candidate/JobOpen310WebController/init.hr",
 "toss":"https://toss.im/career/jobs",
 "pwc":"https://www.pwc.com/kr/ko/career/experienced.html",
 "kofia":"https://www.kofia.or.kr/brd/m_96/list.do",
 "saramin_detail":"https://www.saramin.co.kr/zf_user/jobs/relay/view-detail?rec_idx=55742320",
 "deloitte_detail":"https://join.deloitte.co.kr/WiseRecruit2/User/RecruitView.aspx?ridx=5263",
}
async def one(b,name,url):
    ctx=await b.new_context(user_agent=UA,locale="ko-KR")
    page=await ctx.new_page()
    reqs=[]
    page.on("response",lambda r: reqs.append([r.status,r.request.method,r.url]) if r.request.resource_type in("xhr","fetch") else None)
    out={"url":url}
    try:
        await page.goto(url,timeout=60000,wait_until="domcontentloaded")
        await page.wait_for_timeout(6000)
        out["text"]=(await page.evaluate("document.body.innerText"))[:4000]
        out["links"]=(await page.evaluate("[...document.querySelectorAll('a')].map(a=>[a.getAttribute('href'),a.getAttribute('onclick'),a.innerText.trim().slice(0,60)]).filter(x=>x[2]||x[1])"))[:150]
    except Exception as e:
        out["error"]=str(e)[:300]
    out["xhr"]=reqs[:60]
    await ctx.close()
    return out
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch()
        res={}
        for k,u in TARGETS.items():
            res[k]=await one(b,k,u)
        await b.close()
    json.dump(res,open("out/probe2.json","w"),ensure_ascii=False,indent=1)
asyncio.run(main())
