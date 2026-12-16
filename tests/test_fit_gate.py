import asyncio
from app.engine import fit

PAGE = "We help hospitals schedule night-shift nurses. " * 8

def test_judge():
    ok = {"fits": True, "score": 8, "reason": "hospital staffing", "evidence_quote": "help hospitals schedule night-shift nurses"}
    assert fit.judge(ok, PAGE)["fits"]
    bad_quote = dict(ok, evidence_quote="we are building rockets")
    v = fit.judge(bad_quote, PAGE)
    assert not v["fits"] and v["fact"] == ""          # quote not on page: rejected
    assert not fit.judge(dict(ok, score=5), PAGE)["fits"]   # weak fit: rejected
    assert not fit.judge(None, PAGE)["fits"]

def test_assess(monkeypatch=None):
    async def scrape(url, max_depth=0): return {"content_summary": PAGE}
    answers = [None, {"fits": True, "score": 9, "reason": "r", "evidence_quote": "schedule night-shift nurses"}]
    async def llm(prompt, **kw): return answers.pop(0)
    fit.scrape_company_website, fit.call_llm_json = scrape, llm
    assert asyncio.run(fit.assess_fit("a.com", "A", "CEO", "icp", "offer")) is None   # model down: retry, not reject
    assert asyncio.run(fit.assess_fit("a.com", "A", "CEO", "icp", "offer"))["fits"]
    async def empty(url, max_depth=0): return {"content_summary": "x"}
    fit.scrape_company_website = empty
    assert not asyncio.run(fit.assess_fit("a.com", "A", "CEO", "icp", "offer"))["fits"]  # no page: no send

if __name__ == "__main__":
    test_judge(); test_assess(); print("fit gate pass")
