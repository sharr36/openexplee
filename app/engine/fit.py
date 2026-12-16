"""Fit gate: a lead is written to only when we can say, from its own website, why it needs the offer."""
import re
from typing import Any, Dict, Optional

from app.engine.llm import call_llm_json
from app.engine.scraper import scrape_company_website

MIN_SCORE = 6


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


def judge(answer: Any, page_text: str) -> Dict[str, Any]:
    """Turns the model answer into a verdict. A reason with no quote that is on the page is not evidence."""
    if not isinstance(answer, dict):
        return {"fits": False, "score": 0, "reason": "no usable answer", "fact": ""}
    quote = str(answer.get("evidence_quote") or "").strip()
    try:
        score = int(answer.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    reason = str(answer.get("reason") or "").strip()
    on_page = bool(quote) and _norm(quote) in _norm(page_text)
    fits = bool(answer.get("fits")) and score >= MIN_SCORE and bool(reason) and on_page
    if answer.get("fits") and not on_page:
        reason = f"{reason} (quote not found on the page, so rejected)".strip()
    return {"fits": fits, "score": score, "reason": reason, "fact": quote if on_page else ""}


async def assess_fit(domain: str, company: str, title: str, icp: str, offer: str, url: str = "") -> Optional[Dict[str, Any]]:
    """Returns a verdict, or None when the model could not answer (try again later, do not reject)."""
    # A lead can carry the page its address came from: a career office page says more than the university homepage.
    page = await scrape_company_website(url or f"https://{domain}", max_depth=0)
    text = (page.get("content_summary") or "")[:4000]
    if len(text.strip()) < 200:
        return {"fits": False, "score": 0, "reason": "website gave no readable content", "fact": ""}
    prompt = f"""You decide if a company needs our offer. Use only the page text below. Never guess.

Our offer: {offer}
Who we want: {icp}
Company: {company} ({domain}); person's title: {title}

Page text:
{text}

Score 0-10: does this company clearly have the problem our offer solves, or the situation we serve?
Be strict: a generic company that merely could use anything scores 3 or less.
Answer in JSON only: {{"fits": true|false, "score": 0-10, "reason": "one plain sentence, about them",
"evidence_quote": "an exact phrase of at most 25 words copied from the page text that proves the reason"}}"""
    answer = await call_llm_json(prompt, task="fit")
    if answer is None:
        return None
    verdict = judge(answer, text)
    verdict["page"] = text
    return verdict
