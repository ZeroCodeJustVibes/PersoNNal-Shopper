"""LLM access. Two providers (Settings → AI provider):

- "openrouter": OpenRouter chat completions (any model; web plugin for research).
- "claude_code": your local Claude Code CLI in headless mode, i.e. your Claude Pro/Max
  subscription (WebSearch/WebFetch tools for research). See claude_code.py.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

import httpx

from .config import env, get_setting

log = logging.getLogger("shopper.ai")


class AIError(Exception):
    pass


def provider() -> str:
    return (get_setting("ai_provider") or "openrouter").strip().lower()


def is_configured(cheap: bool = False) -> bool:
    """AI usable? `cheap=True` asks about the high-volume background tasks (listing filter,
    sale-deal scoring), which can be switched off for Claude Code to save subscription usage."""
    if provider() == "claude_code":
        from . import claude_code

        if cheap and not get_setting("claude_code_background"):
            return False
        return claude_code.binary() is not None
    return bool(get_setting("openrouter_api_key"))


def model_label() -> str:
    if provider() == "claude_code":
        return f"Claude Code · {get_setting('claude_code_model')}"
    return get_setting("ai_model")


async def chat(messages: list[dict], *, cheap: bool = False, web: bool = False,
               max_tokens: int = 8000, temperature: Optional[float] = None) -> str:
    if provider() == "claude_code":
        from . import claude_code

        model = get_setting("claude_code_cheap_model" if cheap else "claude_code_model")
        try:
            return await claude_code.complete(messages, model=model, web=web)
        except claude_code.ClaudeCodeError as e:
            raise AIError(str(e)) from e
    model = (get_setting("ai_cheap_model") if cheap else None) or get_setting("ai_model")
    return await _openrouter(messages, model=model, web=web, max_tokens=max_tokens, temperature=temperature)


async def _openrouter(messages: list[dict], *, model: str, web: bool, max_tokens: int,
                      temperature: Optional[float]) -> str:
    key = get_setting("openrouter_api_key")
    if not key:
        raise AIError("No OpenRouter API key configured (Settings or OPENROUTER_API_KEY).")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        body["temperature"] = temperature
    if web:
        body["plugins"] = [{"id": "web", "max_results": env.ai_web_max_results}]
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Title": "PersoNNal Shopper",
    }
    if get_setting("public_base_url"):
        headers["HTTP-Referer"] = get_setting("public_base_url")
    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post(f"{env.openrouter_base_url}/chat/completions", json=body, headers=headers)
    if r.status_code != 200:
        raise AIError(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    if data.get("error"):
        raise AIError(f"OpenRouter error: {data['error']}")
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError) as e:
        raise AIError(f"Unexpected OpenRouter response: {str(data)[:300]}") from e
    content = msg.get("content") or ""
    if isinstance(content, list):  # some providers return content parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    # keep URL citations from the web plugin, useful as extra shop links
    ann = msg.get("annotations") or []
    if ann:
        urls = [a.get("url_citation", {}).get("url") for a in ann if a.get("type") == "url_citation"]
        log.debug("web citations: %s", urls)
    return content


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in a model reply (tolerates ``` fences and prose)."""
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise AIError("Model reply contained no JSON")
    opener = t[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return json.loads(t[start:i + 1])
    raise AIError("Could not parse JSON from model reply")


# ------------------------------------------------------------------ prompts

RESEARCH_SYSTEM = """You are a meticulous personal shopping researcher for a buyer in {region_name}.
Your job: turn a shopping-list entry into 3-6 concrete, currently purchasable product candidates
(specific brand + model, no generic categories) that fit the purpose, quality expectations and budget.

Rules:
- Use web search to check that products are current (not discontinued) and to find real prices.
- Prefer shops that deliver to {region_name}. Typical shops: {shops}.
- EVERY candidate must come with 1-4 direct product-page URLs (one product per page, not search or
  category pages) at shops, preferably ones you saw in your web search results. If no shop page can be
  found, give the manufacturer's product page. Never construct or guess URL patterns.
- `search_query` must be a short query (brand + model number) that finds exactly this product
  on price comparison sites and classifieds.
- Prices in {currency}. Be honest about trade-offs.
- Respect the user's feedback and do NOT re-suggest declined products.

Reply with JSON only, matching:
{{"summary": "2-4 sentences on the market situation and what matters for this purchase",
  "candidates": [{{"title": "Brand Model", "brand": "", "model": "", "reasoning": "why it fits",
     "pros": ["..."], "cons": ["..."], "search_query": "brand model",
     "est_price_low": 0, "est_price_high": 0, "target_price": 0,
     "offers": [{{"shop": "", "url": "https://...", "price": 0, "currency": "{currency}", "condition": "new"}}]}}]}}
`target_price` = a good-deal price worth waiting for (realistic, based on price history if known)."""

REGION_INFO = {
    "CH": ("Switzerland", "CHF", "Digitec, Galaxus, Brack, Interdiscount, MediaMarkt.ch, Microspot, Fust, Conrad.ch, Steg, Mediamarkt"),
    "DE": ("Germany", "EUR", "Amazon.de, MediaMarkt, Saturn, Otto, Alternate, Mindfactory, Cyberport, notebooksbilliger, Galaxus.de"),
    "AT": ("Austria", "EUR", "Amazon.de, MediaMarkt.at, Cyberport.at, e-tec, Galaxus.at, electronic4you, Hartlauer"),
}


async def research(item, declined: list, approved: list, extra_hint: str = "") -> dict:
    region_name, cur, shops = REGION_INFO.get(item.region, REGION_INFO["DE"])
    lines = [
        f"Item: {item.name}",
        f"Needed for: {item.purpose or '-'}",
        f"Quality expectations: {item.quality or '-'}",
        f"Budget: {item.price_min or '?'} – {item.price_max or '?'} {item.currency}",
        f"Second-hand acceptable: {'yes' if item.allow_used else 'no'}",
    ]
    if item.notes:
        lines.append(f"Notes: {item.notes}")
    if approved:
        lines.append("Already approved (keep similar direction, do not repeat): " + "; ".join(c.title for c in approved))
    if declined:
        lines.append("Declined by user (do not suggest again):")
        lines += [f"- {c.title}" + (f" — reason: {c.decline_reason}" if c.decline_reason else "") for c in declined]
    if item.feedback:
        lines.append(f"User feedback to refine the search: {item.feedback}")
    if extra_hint:
        lines.append(extra_hint)
    reply = await chat(
        [
            {"role": "system", "content": RESEARCH_SYSTEM.format(region_name=region_name, shops=shops, currency=item.currency or cur)},
            {"role": "user", "content": "\n".join(lines)},
        ],
        web=bool(get_setting("ai_web_search")),
    )
    data = extract_json(reply)
    if isinstance(data, list):
        data = {"candidates": data}
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        raise AIError("Model reply did not contain a candidates list")
    return data


FILTER_SYSTEM = """You check marketplace/price-comparison listings against a wanted product.
For each numbered listing decide whether it IS the wanted product (same model; a bundle that
includes it is fine). Accessories, spare parts, cases, defective items, 'wanted' ads, different
models or generations are NOT matches. Reply with JSON only: {"matches": [indices of matching listings]}"""


async def filter_listings(product: str, listings: list) -> Optional[list[int]]:
    """Return indices of listings that match `product`, or None if the AI is unavailable."""
    if not listings or not is_configured(cheap=True):
        return None
    rows = "\n".join(f"{i}. {l.title} — {l.price if l.price is not None else '?'} {l.currency} ({l.source}, {l.condition})"
                     for i, l in enumerate(listings))
    try:
        reply = await chat(
            [{"role": "system", "content": FILTER_SYSTEM},
             {"role": "user", "content": f"Wanted product: {product}\n\nListings:\n{rows}"}],
            cheap=True, max_tokens=1500,
        )
        data = extract_json(reply)
        idx = data.get("matches", []) if isinstance(data, dict) else data
        return [int(i) for i in idx if str(i).lstrip("-").isdigit() and 0 <= int(i) < len(listings)]
    except Exception as e:
        log.warning("AI listing filter failed, falling back to keyword match: %s", e)
        return None


ADVICE_SYSTEM = """You are a price analyst helping a private buyer decide WHEN and WHERE to buy.
Given current offers and the observed price history, answer with JSON only:
{"verdict": "buy" | "wait" | "watch",
 "target_price": number,          // realistic good-deal price for new condition
 "used_target_price": number|null, // fair second-hand price, null if not relevant
 "best_offer_url": "url or empty",
 "advice": "3-6 short sentences: is the current price good vs history, seasonal sales (Black Friday,
            Cyber Monday, Singles Day, new model launches), used vs new trade-off, and a concrete recommendation."}"""


async def advise(item, candidate, stats: dict, offers: list) -> dict:
    offer_lines = "\n".join(
        f"- {o.shop or o.source} [{o.condition}] {o.price} {o.currency} {o.url}" for o in offers if o.price is not None
    )[:6000]
    user = (
        f"Product: {candidate.title}\nPurpose: {item.purpose}\nBudget: {item.price_min}–{item.price_max} {item.currency}\n"
        f"Second-hand ok: {item.allow_used}\nRegion: {item.region}\n\nPrice statistics (JSON):\n{json.dumps(stats, default=str)}\n\n"
        f"Current offers:\n{offer_lines or '(none)'}"
    )
    reply = await chat([{"role": "system", "content": ADVICE_SYSTEM}, {"role": "user", "content": user}],
                       web=bool(get_setting("ai_web_search")), max_tokens=3000)
    data = extract_json(reply)
    if not isinstance(data, dict):
        raise AIError("Advice reply was not an object")
    return data


DEAL_SYSTEM = """You help a private buyer spot sale items worth their attention.
You get (a) their shopping list with purposes, (b) an optional interest profile (activities, sizes,
brands, no-gos) and (c) discounted products from outdoor/sports shop sale pages.

Score every product 0-100 for how interesting it is to THIS person:
- 90-100: it is (or directly fulfils) an item on the shopping list and fits budget/quality.
- 60-89: not on the list, but clearly useful given the activities/needs the list and profile imply
  (e.g. list has "hiking boots for alpine tours" -> merino socks, gaiters, a good alpine backpack).
- 30-59: loosely related. 0-29: unrelated, wrong gender/size if known, or excluded by the profile.
A big discount alone does not make something relevant. Keep reasons under 15 words.
Reply with JSON only: {"deals": [{"i": index, "score": 0-100, "item_id": shopping-list id or null, "reason": "..."}]}"""


async def score_deals(items: list, interests: str, deals: list) -> Optional[list[dict]]:
    """Return [{"i", "score", "item_id", "reason"}] or None when AI is unavailable/failed."""
    if not deals or not is_configured(cheap=True):
        return None
    shopping = "\n".join(
        f"[{it.id}] {it.name} — for: {it.purpose or '-'}; quality: {it.quality or '-'}; "
        f"budget ≤ {it.price_max or '?'} {it.currency}; used ok: {it.allow_used}" for it in items
    ) or "(empty)"
    rows = "\n".join(
        f"{i}. {d.brand + ' ' if d.brand and d.brand.lower() not in d.title.lower() else ''}{d.title} — "
        f"{d.price} {d.currency} (was {d.old_price}, -{d.discount:.0f}%)" for i, d in enumerate(deals)
    )
    try:
        reply = await chat(
            [{"role": "system", "content": DEAL_SYSTEM},
             {"role": "user", "content": f"Shopping list:\n{shopping}\n\nInterest profile:\n{interests or '(none)'}\n\nSale products:\n{rows}"}],
            cheap=True, max_tokens=6000,
        )
        data = extract_json(reply)
        rows_out = data.get("deals", []) if isinstance(data, dict) else data
        out = []
        for r in rows_out:
            try:
                i = int(r["i"])
                if 0 <= i < len(deals):
                    item_id = r.get("item_id")
                    out.append({"i": i, "score": max(0, min(100, int(float(r.get("score", 0))))),
                                "item_id": int(item_id) if str(item_id).isdigit() else None,
                                "reason": str(r.get("reason") or "")[:200]})
            except (KeyError, TypeError, ValueError):
                continue
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("AI deal scoring failed, using keyword matching: %s", e)
        return None


LINKS_SYSTEM = """Find where this exact product can be bought online by a buyer in {region_name}.
Use web search. Return direct product-page URLs (one product per page; no search, category or
comparison-overview pages) at shops that deliver to {region_name}; if you find none, the manufacturer's
product page. Only URLs you actually saw in search results - never construct or guess them.
Reply with JSON only: {{"links": [{{"url": "https://...", "shop": "", "price": number|null, "currency": "{currency}"}}]}}"""


async def find_links(title: str, search_query: str, region: str, currency: str) -> list[dict]:
    """Targeted web search for product pages of one candidate (used when research produced no usable link)."""
    region_name, cur, _ = REGION_INFO.get(region, REGION_INFO["DE"])
    reply = await chat(
        [{"role": "system", "content": LINKS_SYSTEM.format(region_name=region_name, currency=currency or cur)},
         {"role": "user", "content": f"Product: {title}\nSearch terms: {search_query or title}"}],
        web=True, max_tokens=2000,
    )
    data = extract_json(reply)
    links = data.get("links", []) if isinstance(data, dict) else data
    return [l for l in links if isinstance(l, dict) and str(l.get("url", "")).startswith("http")][:5]
