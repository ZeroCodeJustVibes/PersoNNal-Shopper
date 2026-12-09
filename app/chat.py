"""Review chat: ask the AI why it picked a candidate, how candidates differ, and refine the search.

The conversation is stored per item (ChatMessage), shown in the review UI, and handed to the next
research run so the AI keeps what the user said.
"""
from __future__ import annotations

import json
import logging

from sqlmodel import Session, select

from . import ai, events
from .db import session_scope
from .models import Candidate, ChatMessage, Item, Offer
from .pricing import candidate_stats, effective_price

log = logging.getLogger("shopper.chat")

HISTORY_TURNS = 30        # messages sent to the AI per reply
RESEARCH_TURNS = 16       # messages handed to the next research run
_pending: set[int] = set()  # item ids waiting for an AI reply


def is_pending(item_id: int) -> bool:
    return item_id in _pending


def messages(s: Session, item_id: int) -> list[ChatMessage]:
    return list(s.exec(select(ChatMessage).where(ChatMessage.item_id == item_id).order_by(ChatMessage.id)).all())


def as_dict(m: ChatMessage) -> dict:
    d = m.model_dump()
    d["actions"] = json.loads(m.actions or "[]")
    return d


def add(s: Session, item_id: int, role: str, content: str, actions: list | None = None, error: bool = False) -> ChatMessage:
    m = ChatMessage(item_id=item_id, role=role, content=content, actions=json.dumps(actions or []), error=error)
    s.add(m)
    s.commit()
    s.refresh(m)
    return m


def note(item_id: int, text: str) -> None:
    """App event in the conversation (e.g. research re-run). Only added when a conversation exists."""
    with session_scope() as s:
        if s.exec(select(ChatMessage.id).where(ChatMessage.item_id == item_id)).first() is None:
            return
        add(s, item_id, "event", text)
    events.publish("chat", item_id=item_id)


def _fmt(v, cur: str) -> str:
    return "?" if v is None else f"{v:.0f} {cur}"


def context(s: Session, item: Item) -> tuple[str, set[int]]:
    cur = item.currency
    lines = [
        f"Item: {item.name}",
        f"Needed for: {item.purpose or '-'}",
        f"Quality expectations: {item.quality or '-'}",
        f"Budget: {item.price_min or '?'} – {item.price_max or '?'} {cur}",
        f"Region: {item.region}; second-hand acceptable: {'yes' if item.allow_used else 'no'}",
    ]
    if item.notes:
        lines.append(f"Notes: {item.notes}")
    if item.feedback:
        lines.append(f"Last refine instructions: {item.feedback}")
    if item.research_summary:
        lines.append(f"\nYour research summary: {item.research_summary}")
    cands = s.exec(select(Candidate).where(Candidate.item_id == item.id).order_by(Candidate.id)).all()
    lines.append("\nCandidates:")
    for c in cands:
        st = candidate_stats(s, c, cur, days=30)
        offers = [o for o in s.exec(select(Offer).where(Offer.candidate_id == c.id, Offer.active == True)).all()  # noqa: E712
                  if effective_price(o, cur) is not None]
        offers.sort(key=lambda o: effective_price(o, cur))
        status = c.status + (f" (reason: {c.decline_reason})" if c.decline_reason else "")
        lines += [
            f"\n[id {c.id}] {c.title} — status: {status}",
            f"  why picked: {c.reasoning or '-'}",
            f"  pros: {c.pros.replace(chr(10), '; ') or '-'}",
            f"  cons: {c.cons.replace(chr(10), '; ') or '-'}",
            f"  estimated price: {_fmt(c.est_price_low, cur)} – {_fmt(c.est_price_high, cur)}; "
            f"target price: {_fmt(c.target_price, cur)}",
            f"  now: best new {_fmt(st.get('current_new'), cur)}, best used {_fmt(st.get('current_used'), cur)}, "
            f"lowest new seen {_fmt(st.get('min_new'), cur)}",
        ]
        if offers:
            lines.append("  offers: " + "; ".join(f"{o.shop or o.source} {_fmt(effective_price(o, cur), cur)}"
                                                  f" ({o.condition})" for o in offers[:5]))
        if c.advice:
            lines.append(f"  price advice ({c.advice_verdict}): {c.advice[:300]}")
    return "\n".join(lines), {c.id for c in cands}


def _history(msgs: list[ChatMessage], n: int) -> list[dict]:
    out: list[dict] = []
    for m in msgs[-n:]:
        if m.error:
            continue
        if m.role == "event":
            role, text = "user", f"(app note: {m.content})"
        else:
            role, text = m.role, m.content
        if out and out[-1]["role"] == role:  # keep strict user/assistant alternation
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def conversation_for_research(s: Session, item_id: int) -> str:
    msgs = [m for m in messages(s, item_id) if not m.error][-RESEARCH_TURNS:]
    label = {"user": "User", "assistant": "You", "event": "App"}
    return "\n".join(f"{label.get(m.role, m.role)}: {m.content[:600]}" for m in msgs)


async def reply(item_id: int) -> None:
    """Generate the assistant's answer to the latest user message (runs in the background)."""
    if item_id in _pending:
        return
    _pending.add(item_id)
    events.publish("chat", item_id=item_id, pending=True)
    try:
        with session_scope() as s:
            item = s.get(Item, item_id)
            if not item:
                return
            ctx, ids = context(s, item)
            hist = _history(messages(s, item_id), HISTORY_TURNS)
        if not hist:
            return
        try:
            res = await ai.review_chat(ctx, hist, ids)
            with session_scope() as s:
                add(s, item_id, "assistant", res["reply"], res["actions"])
        except Exception as e:  # noqa: BLE001
            log.warning("review chat failed for item %s: %s", item_id, e)
            with session_scope() as s:
                add(s, item_id, "assistant", f"{type(e).__name__}: {e}", error=True)
    finally:
        _pending.discard(item_id)
        events.publish("chat", item_id=item_id)


def mark_applied(s: Session, msg: ChatMessage, idx: int) -> dict:
    acts = json.loads(msg.actions or "[]")
    acts[idx]["applied"] = True
    msg.actions = json.dumps(acts)
    s.add(msg)
    s.commit()
    return acts[idx]

