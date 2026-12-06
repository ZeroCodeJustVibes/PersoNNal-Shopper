"""Source registry: which comparison / marketplace sources apply to which region."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from . import ebay, geizhals, kleinanzeigen, ricardo, toppreise, tutti, willhaben
from .base import FetchError, Listing, host_of
from .generic import fetch_product

log = logging.getLogger("shopper.sources")

SearchFn = Callable[[str, str], Awaitable[list[Listing]]]

# New-goods price comparison per region
COMPARISON: dict[str, dict[str, SearchFn]] = {
    "CH": {"toppreise": toppreise.search, "geizhals": geizhals.search},
    "DE": {"geizhals": geizhals.search},
    "AT": {"geizhals": geizhals.search},
}

# Second-hand marketplaces per region
USED: dict[str, dict[str, SearchFn]] = {
    "CH": {"tutti": tutti.search, "ricardo": ricardo.search},
    "DE": {"kleinanzeigen": kleinanzeigen.search, "ebay": ebay.search},
    "AT": {"willhaben": willhaben.search, "ebay": ebay.search},
}

USED_SOURCES = {"tutti", "ricardo", "kleinanzeigen", "ebay", "willhaben"}


@dataclass
class SourceResult:
    source: str
    listings: list[Listing]
    error: str = ""
    blocked: bool = False


async def _run(name: str, fn: SearchFn, query: str, region: str) -> SourceResult:
    try:
        return SourceResult(name, await fn(query, region))
    except FetchError as e:
        log.warning("%s search failed: %s", name, e)
        return SourceResult(name, [], str(e), e.blocked)
    except Exception as e:  # parser bug etc. must not kill the worker
        log.exception("%s search crashed", name)
        return SourceResult(name, [], f"{type(e).__name__}: {e}")


async def search_many(kind: str, query: str, region: str) -> list[SourceResult]:
    table = COMPARISON if kind == "comparison" else USED
    fns = table.get(region.upper(), table["DE"])
    return list(await asyncio.gather(*(_run(n, f, query, region.upper()) for n, f in fns.items())))


async def refresh_offer(url: str) -> Listing | None:
    """Re-read the current price of a single offer page (shop, Geizhals/Toppreise product,
    or marketplace ad) via structured data."""
    return await fetch_product(url)


__all__ = ["Listing", "FetchError", "SourceResult", "search_many", "refresh_offer", "host_of",
           "USED_SOURCES", "COMPARISON", "USED"]
