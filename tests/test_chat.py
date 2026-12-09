"""Review chat: stored per item, context for the AI, one-click actions, handed to the next research run."""
from fastapi.testclient import TestClient
from sqlmodel import select

import app.chat as chat
import app.research as research
from app import ai
from app.claude_code import flatten
from app.db import init_db, session_scope
from app.main import app
from app.models import Candidate, CandidateStatus, ChatMessage, Item, Offer

from .test_flow import fake_ai, fake_sources


def _item_with_candidates():
    with session_scope() as s:
        item = Item(name="Akkuschrauber", purpose="Möbel aufbauen", price_max=200, region="CH", currency="CHF",
                    status="review")
        s.add(item)
        s.commit()
        a = Candidate(item_id=item.id, title="Makita DDF485Z", reasoning="brushless, light", pros="light\n18V",
                      cons="no battery", search_query="Makita DDF485Z")
        b = Candidate(item_id=item.id, title="Bosch GSR 18V-55", reasoning="good value")
        s.add(a)
        s.add(b)
        s.commit()
        s.add(Offer(candidate_id=a.id, source="shop", shop="Digitec", url="https://d.ch/makita", price=139.0,
                    currency="CHF"))
        s.commit()
        return item.id, a.id, b.id


def _fake_chat(monkeypatch, reply):
    seen = []

    async def review_chat(context, history, candidate_ids):
        seen.append((context, history, candidate_ids))
        return reply(candidate_ids) if callable(reply) else reply
    monkeypatch.setattr(ai, "is_configured", lambda *a, **k: True)
    monkeypatch.setattr(ai, "review_chat", review_chat)
    return seen


async def test_chat_roundtrip_and_actions(monkeypatch):
    init_db()
    item_id, a_id, b_id = _item_with_candidates()
    seen = _fake_chat(monkeypatch, lambda ids: {
        "reply": "**Makita** is lighter.\n\n- 1.7 kg\n- brushless",
        "actions": [{"type": "decline", "candidate_id": b_id, "reason": "too heavy", "label": "Decline Bosch"},
                    {"type": "set_target", "candidate_id": a_id, "target_price": 119, "label": "Target 119"},
                    {"type": "refine", "feedback": "only brushless, under 1.5 kg", "label": "Search lighter"}]})
    spawned = []
    monkeypatch.setattr("app.main.spawn", lambda coro: spawned.append(coro))
    client = TestClient(app)

    assert client.get(f"/api/items/{item_id}/chat").json()["messages"] == []
    r = client.post(f"/api/items/{item_id}/chat", json={"message": "Why Makita and not Bosch?"})
    assert r.status_code == 200 and r.json()["role"] == "user"
    await spawned.pop()  # the background reply

    context, history, ids = seen[0]
    assert ids == {a_id, b_id}
    assert f"[id {a_id}] Makita DDF485Z" in context and "brushless, light" in context and "Digitec 139 CHF" in context
    assert "Möbel aufbauen" in context
    assert history == [{"role": "user", "content": "Why Makita and not Bosch?"}]

    msgs = client.get(f"/api/items/{item_id}/chat").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"].startswith("**Makita**") and len(msgs[1]["actions"]) == 3
    mid = msgs[1]["id"]

    # apply: decline Bosch, set target on Makita
    assert client.post(f"/api/items/{item_id}/chat/{mid}/actions/0").json()["applied"] is True
    assert client.post(f"/api/items/{item_id}/chat/{mid}/actions/0").status_code == 409  # only once
    client.post(f"/api/items/{item_id}/chat/{mid}/actions/1")
    with session_scope() as s:
        bosch, makita = s.get(Candidate, b_id), s.get(Candidate, a_id)
        assert bosch.status == CandidateStatus.DECLINED and bosch.decline_reason == "too heavy"
        assert makita.target_price == 119

    # apply: refine -> research started with the AI's instructions
    client.post(f"/api/items/{item_id}/chat/{mid}/actions/2")
    assert len(spawned) == 1
    spawned.pop().close()
    with session_scope() as s:
        assert s.get(Item, item_id).feedback == "only brushless, under 1.5 kg"

    msgs = client.get(f"/api/items/{item_id}/chat").json()["messages"]
    assert [m["role"] for m in msgs][-3:] == ["event", "event", "event"]  # "User applied: ..."

    # second question: history keeps alternation, app notes folded into user turns
    client.post(f"/api/items/{item_id}/chat", json={"message": "And the battery?"})
    await spawned.pop()
    hist = seen[1][1]
    assert [h["role"] for h in hist] == ["user", "assistant", "user"]
    assert "User applied: Decline Bosch" in hist[2]["content"] and hist[2]["content"].endswith("And the battery?")

    assert client.post(f"/api/items/{item_id}/chat", json={"message": "  "}).status_code == 400
    assert client.delete(f"/api/items/{item_id}/chat").json() == {"ok": True}
    assert client.get(f"/api/items/{item_id}/chat").json()["messages"] == []


async def test_chat_error_is_stored(monkeypatch):
    init_db()
    item_id, *_ = _item_with_candidates()
    monkeypatch.setattr(ai, "is_configured", lambda *a, **k: True)

    async def boom(*a, **k):
        raise ai.AIError("rate limited")
    monkeypatch.setattr(ai, "review_chat", boom)
    with session_scope() as s:
        chat.add(s, item_id, "user", "hi")
    await chat.reply(item_id)
    with session_scope() as s:
        last = chat.messages(s, item_id)[-1]
        assert last.role == "assistant" and last.error and "rate limited" in last.content
        assert not chat.is_pending(item_id)


def test_chat_without_ai(monkeypatch):
    init_db()
    item_id, *_ = _item_with_candidates()
    monkeypatch.setattr(ai, "is_configured", lambda *a, **k: False)
    r = TestClient(app).post(f"/api/items/{item_id}/chat", json={"message": "hi"})
    assert r.status_code == 400


async def test_conversation_goes_into_research(monkeypatch):
    init_db()
    fake_ai(monkeypatch)
    fake_sources(monkeypatch)
    got = {}

    async def research_fn(item, declined, approved, extra_hint="", conversation=""):
        got["conversation"] = conversation
        return {"summary": "", "candidates": [{"title": "Makita DDF484Z", "search_query": "Makita DDF484Z"}]}
    monkeypatch.setattr(ai, "research", research_fn)
    item_id, *_ = _item_with_candidates()
    with session_scope() as s:
        chat.add(s, item_id, "user", "I mostly need it for furniture, weight matters most")
        chat.add(s, item_id, "assistant", "Then the Makita is the better pick.")
    await research.run_research(item_id)

    assert "User: I mostly need it for furniture" in got["conversation"]
    assert "You: Then the Makita" in got["conversation"]
    with session_scope() as s:
        events = [m.content for m in s.exec(select(ChatMessage).where(ChatMessage.item_id == item_id,
                                                                     ChatMessage.role == "event")).all()]
    assert events[0].startswith("Research re-run started")
    assert events[-1] == "Research finished. New candidates: Makita DDF484Z."


async def test_no_chat_no_notes(monkeypatch):
    init_db()
    fake_ai(monkeypatch)
    fake_sources(monkeypatch)
    item_id, *_ = _item_with_candidates()
    await research.run_research(item_id)
    with session_scope() as s:
        assert chat.messages(s, item_id) == []


def test_clean_actions():
    raw = [{"type": "approve", "candidate_id": "5"}, {"type": "approve", "candidate_id": 99},
           {"type": "delete_everything"}, {"type": "refine", "feedback": " "},
           {"type": "set_target", "candidate_id": 5, "target_price": "abc"},
           {"type": "refine", "feedback": "lighter", "evil": 1}]
    assert ai._clean_actions(raw, {5}) == [{"type": "approve", "candidate_id": 5},
                                           {"type": "refine", "feedback": "lighter"}]
    assert ai._clean_actions("nope", {5}) == []


async def test_review_chat_parsing(monkeypatch):
    async def fake(messages, **kw):
        fake.messages = messages
        return fake.reply
    monkeypatch.setattr(ai, "chat", fake)
    fake.reply = '```json\n{"reply": "Hi", "actions": [{"type": "approve", "candidate_id": 1, "label": "ok"}]}\n```'
    assert await ai.review_chat("ctx", [{"role": "user", "content": "q"}], {1}) == \
        {"reply": "Hi", "actions": [{"type": "approve", "candidate_id": 1, "label": "ok"}]}
    assert fake.messages[0]["role"] == "system" and fake.messages[-1] == {"role": "user", "content": "q"}
    fake.reply = "Just plain text, no JSON."
    assert await ai.review_chat("ctx", [{"role": "user", "content": "q"}], {1}) == \
        {"reply": "Just plain text, no JSON.", "actions": []}


def test_claude_code_flatten_keeps_speakers():
    assert flatten([{"role": "user", "content": "one"}]) == "one"
    out = flatten([{"role": "user", "content": "ctx"}, {"role": "assistant", "content": "ok"},
                   {"role": "user", "content": "why?"}])
    assert "User: ctx" in out and "Assistant: ok" in out and out.endswith("Reply to the user's latest message:\nwhy?")
