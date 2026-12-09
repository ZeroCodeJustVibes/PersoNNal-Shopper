from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ItemStatus:
    DRAFT = "draft"            # just added, no research yet
    RESEARCHING = "researching"
    REVIEW = "review"          # candidates waiting for approve/decline
    TRACKING = "tracking"      # at least one approved candidate, worker watches prices
    BOUGHT = "bought"
    ARCHIVED = "archived"


class CandidateStatus:
    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"


class Item(SQLModel, table=True):
    """A line on the shopping list."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    purpose: str = ""          # what do I need it for
    quality: str = ""          # quality expectations, e.g. "mid-range, quiet, 5y warranty"
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    currency: str = "CHF"
    region: str = "CH"         # CH | DE | AT
    allow_used: bool = False
    notes: str = ""
    status: str = ItemStatus.DRAFT
    feedback: str = ""         # latest "refine the search" text
    last_error: str = ""
    research_summary: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_checked: Optional[datetime] = None


class Candidate(SQLModel, table=True):
    """A concrete product the AI proposed for an item."""

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="item.id", index=True)
    title: str
    brand: str = ""
    model: str = ""
    reasoning: str = ""
    pros: str = ""
    cons: str = ""
    search_query: str = ""
    est_price_low: Optional[float] = None
    est_price_high: Optional[float] = None
    target_price: Optional[float] = None   # alert when best price <= this
    used_target_price: Optional[float] = None
    status: str = CandidateStatus.PENDING
    decline_reason: str = ""
    advice: str = ""
    advice_verdict: str = ""               # buy | wait | watch
    advice_at: Optional[datetime] = None
    image_url: str = ""
    last_discovery: Optional[datetime] = None  # last web search for new shops
    created_at: datetime = Field(default_factory=utcnow)


class Offer(SQLModel, table=True):
    """One place a candidate can be bought (shop page, comparison listing or used ad)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    candidate_id: int = Field(foreign_key="candidate.id", index=True)
    source: str                # shop | geizhals | toppreise | tutti | ricardo | kleinanzeigen | ebay
    shop: str = ""
    title: str = ""
    url: str
    condition: str = "new"     # new | used
    price: Optional[float] = None
    currency: str = ""
    shipping: Optional[float] = None
    available: Optional[bool] = None
    image_url: str = ""
    location: str = ""
    active: bool = True        # False when the user hides it or it disappeared
    error: str = ""
    first_seen: datetime = Field(default_factory=utcnow)
    last_checked: Optional[datetime] = None


class PricePoint(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    offer_id: int = Field(foreign_key="offer.id", index=True)
    price: float
    ts: datetime = Field(default_factory=utcnow, index=True)


class Alert(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: Optional[int] = Field(default=None, index=True)
    candidate_id: Optional[int] = None
    offer_id: Optional[int] = None
    kind: str                  # target_hit | price_drop | new_used | back_in_stock | info
    title: str
    message: str = ""
    url: str = ""
    sent: bool = False
    read: bool = False
    created_at: datetime = Field(default_factory=utcnow, index=True)


class Setting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str = ""


class SaleWatch(SQLModel, table=True):
    """A shop sale/outlet page that is scanned for good deals matching the user's interests."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    url: str
    page_param: str = "page"      # query parameter for pagination; empty = no pagination
    max_pages: int = 3
    min_discount: float = 30.0    # only consider deals with at least this discount (%)
    render_js: bool = False       # render with Playwright (for JavaScript-only listings)
    enabled: bool = True
    last_checked: Optional[datetime] = None
    last_error: str = ""
    last_count: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class SaleDeal(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    watch_id: int = Field(foreign_key="salewatch.id", index=True)
    url: str = Field(index=True)
    title: str
    brand: str = ""
    price: Optional[float] = None
    old_price: Optional[float] = None
    discount: Optional[float] = None   # percent
    currency: str = ""
    image_url: str = ""
    score: Optional[int] = None        # 0-100 relevance for the user (AI or keyword)
    scored_discount: Optional[float] = None  # discount at the time it was scored
    reason: str = ""
    matched_item_id: Optional[int] = None
    notified_discount: Optional[float] = None
    dismissed: bool = False
    active: bool = True
    first_seen: datetime = Field(default_factory=utcnow)
    last_seen: datetime = Field(default_factory=utcnow)


class ChatMessage(SQLModel, table=True):
    """Review chat with the AI about an item's research (kept per item, fed into the next research run)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="item.id", index=True)
    role: str                      # user | assistant | event (app note, e.g. "research re-run")
    content: str
    actions: str = "[]"            # JSON list of suggested actions (assistant only)
    error: bool = False
    created_at: datetime = Field(default_factory=utcnow)
