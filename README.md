# 🛒 PersoNNal Shopper

A self-hosted, AI-assisted personal shopper with a web UI.

1. **Shopping list**: add what you need, what it's for, your quality expectations, a price range, and whether second-hand is OK.
2. **AI research** (OpenRouter → Claude or any other model, with live web search): proposes 3–6 concrete products with pros and cons, a realistic target price and direct shop links.
3. **Verification**: every shop link is fetched and the real price read from the page's structured data (schema.org JSON-LD / meta tags). Price comparison sites are queried as well: **Toppreise** and **Geizhals** for CH, **Geizhals** for DE/AT.
   **Every candidate always has a ready product link**: the cheapest shop page with a checked price, otherwise a Toppreise/Geizhals product page, otherwise a shop page that couldn't be checked, and as a last resort a comparison-site search. AI links that turn out dead (404) are dropped. If nothing usable is left, a second, targeted AI web search looks for product pages.
4. **Review**: approve or decline each suggestion (a decline reason is fed back to the AI), add free-text feedback and **search again**, or add products and URLs by hand.
5. **Tracking**: a background worker re-checks all approved products every *N* minutes. It stores price history, scans **second-hand markets** if allowed (CH: tutti.ch, ricardo.ch · DE: kleinanzeigen.de, eBay · AT: willhaben.at, eBay) and filters out accessories and wrong models (keyword match first, then a cheap AI pass).
6. **Advice and alerts**: a buy/wait/watch verdict (AI with web context, or rule-based fallback) and price charts. Alerts go to **Telegram** and/or **ntfy**: target price reached, price drop ≥ X %, matching used listing under your used target, back in stock. The web view updates live (Server-Sent Events).

## Sale radar

Watches shop **sale/outlet pages** (presets: Bergzeit, Bergfreunde, Transa, Bächli Bergsport; any other shop can be added by URL) and flags deals that
- are discounted by at least *X %* (set per shop), **and**
- are relevant to you: the AI (cheap model) rates every discounted product 0–100 against your **shopping list** *and* what the list implies you'd like (hiking boots on the list → merino socks or gaiters on sale score high too), plus an optional **interest profile** (activities, sizes, brands, no-gos).

Deals at or above the relevance threshold (default 60) trigger an alert: one grouped Telegram/ntfy message per shop and scan. You're notified again only if the discount grows by 10+ points. Each deal can be dismissed, or tracked with **+ Track**, which adds it to an existing item or as a new item and starts price tracking. Without an AI key, deals are matched to item names by keyword.

The sale-page parser tries embedded JSON first (JSON-LD `StrikethroughPrice`, `__NEXT_DATA__`, `application/json`, `data-product` attributes), then HTML product tiles (`<del>`/`<s>`, `old/strike/uvp/regular` price classes, `-30%` badges). It follows pagination (`?page=N`) up to *N* pages. For shops that count pages from 0, write the parameter as `Page:0`.

**Self-healing scans**
- **Sale page moved (HTTP 404):** the shop's homepage is searched for its sale/outlet link, and the watch is updated. Preset URLs that shops have changed are corrected automatically.
- **Blocked (HTTP 403) or no products found:** the page is retried in a real headless browser, and the watch remembers that setting. Some shops (e.g. Bergfreunde) refuse plain requests, and some (e.g. Bergzeit) load their products with JavaScript. Both need the optional browser add-on, installed once:
  ```bash
  uv sync --extra js && uv run playwright install chromium
  ```
  If a shop also blocks the browser, the error says so. Running at home (not on a server) helps, since many bot walls block datacenter IPs.

Bächli Bergsport has no "sale" page; the presets watch its **Outlet** and **Preissenkung** pages. Outlet discounts there are often only 10–20 %, so lower the minimum discount for it if you want to see them.

## Quick start

```bash
cp .env.example .env      # add OPENROUTER_API_KEY, optionally Telegram + APP_PASSWORD
docker compose up -d --build
```

Open http://localhost:8000. All keys can also be entered in **Settings** in the UI.

Without Docker, using [uv](https://docs.astral.sh/uv/) (installs the right Python and all dependencies from `uv.lock`):

```bash
uv sync                     # add --extra js for the optional Playwright "render JS" mode
uv run personnal-shopper    # or: uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Tests: `uv run pytest`

Add or upgrade dependencies with `uv add <pkg>` / `uv lock --upgrade` and commit `uv.lock`.

### Telegram setup
1. Talk to [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`.
3. Enter both in Settings → *Send test notification*.

Alternative: [ntfy](https://ntfy.sh) – set `NTFY_URL=https://ntfy.sh/<secret-topic>` and subscribe in the ntfy app.

### Use your Claude Pro/Max subscription (Claude Code) instead of an API key

Settings → **AI provider → Claude Code**. The app then runs your local [Claude Code](https://claude.com/claude-code) CLI headless (`claude -p`). Requests go through your normal Claude login and count against your **subscription's usage limits**, not API billing.

- **Running with uv on your PC/NAS** where `claude` is installed and logged in: nothing else to do. Click *Test AI connection*.
- **Docker / headless server**: on a machine where you're logged in, run `claude setup-token`, then put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN=...` (or paste it in Settings). The Docker image includes the Claude Code CLI (build arg `INSTALL_CLAUDE_CODE=true`).
- **Usage**: research and advice use `claude_code_model` (default `sonnet`). Background work (filtering marketplace listings, rating sale deals) uses `claude_code_cheap_model` (default `haiku`) and can be turned off to save usage. Keyword matching is used instead. If the usage limit is hit, the error appears in the UI and the next scheduled run retries.
- **How the CLI is run**: in an empty working directory, with only `WebSearch`/`WebFetch` for research and no tools otherwise (it cannot run commands or touch files), and without `--bare` (which would disable subscription login). `ANTHROPIC_API_KEY` is removed from its environment, so a key set elsewhere can never silently switch billing to the API.
- The token is a credential for your Claude account: keep `.env` private and don't expose this app publicly without `APP_PASSWORD`.

### Models
Defaults: `anthropic/claude-opus-5.5` (research and advice), `anthropic/claude-haiku-5.5` (listing filter). Any OpenRouter model id works. Check the exact ids at https://openrouter.ai/models. Research uses OpenRouter's `web` plugin, which costs a little extra per request; you can turn it off in Settings.

Without an API key the app still works in a reduced mode: the item name is searched on comparison sites, and advice is rule-based.

## Review chat

Every item under review has a **💬 Ask the AI** panel (Review page and item page; the 💬 button on a candidate pre-fills a question about it). Ask why a product was picked, how candidates differ, or which fits your use best. The AI sees the item, its research summary, every candidate with reasoning, pros and cons, and the prices tracked right now.

When it helps, the AI proposes one-click actions under its answer: **search again** with concrete instructions, **approve**/**decline** a candidate, or **set a target price**. Nothing changes until you click.

The conversation is stored per item, and the next research run gets it, so "lighter, and no Bosch" carries over. Re-runs and applied actions appear as small notes in the chat. "Clear" deletes the conversation.

## Search backend (more shops)

The comparison sites only list the shops they partner with. A search backend adds every shop the web knows about. Results from all enabled providers are merged:

| Provider | Setup | What it adds |
|---|---|---|
| **Free web search** (`ddgs` library: Bing, DuckDuckGo, Google, Brave, Mojeek, Yahoo) | none, on by default, installed by `uv sync` | general web results |
| **Brave Search API** | API key (free tier, then paid) | own independent index, sometimes with prices |
| **SerpAPI** Google Shopping | API key (small free tier, then paid) | merchant offers with prices from many shops |
| **SearXNG** | your own instance | general web results, fully self-hosted |

The free web search scrapes the public search pages, so it can be rate-limited if used heavily. With the default discovery interval it stays at a few searches per item per day. If results get thin, add a Brave or SerpAPI key in Settings → Search backend.

(Docker users can start a bundled SearXNG with `docker compose --profile searxng up -d` and set `SEARXNG_URL=http://searxng:8080`.)

How it's used:
- **Research:** the top results are given to the AI as grounding, so it suggests current products with real shop URLs. Afterwards, each candidate is searched (`<product> kaufen`). Each hit that looks like a product page of that product (no reviews, forums, category or search pages, one page per shop) is opened, and its price is read from the page itself. Pages whose title doesn't match the product are dropped. Google Shopping prices are used only when the page has no structured price, and are marked as such.
- **Tracking:** the worker searches each tracked candidate for new shops at most every `SEARCH_DISCOVERY_HOURS` (default 24 h). Re-checking known offers stays on the normal interval.

"Test search" in Settings shows how many results each provider returns.

## How prices are read

| Source | Method |
|---|---|
| Any shop page (Digitec, Galaxus, Brack, MediaMarkt, Amazon, Alternate…) | schema.org `Product/Offer` JSON-LD → embedded Next.js JSON → `product:price` / `itemprop=price` meta |
| Geizhals | search result list (several layout generations) + JSON-LD fallback; product pages via JSON-LD `AggregateOffer.lowPrice` |
| Toppreise | result rows, plus a heuristic "link + nearby price" card fallback |
| tutti.ch, ricardo.ch, willhaben.at | Next.js `__NEXT_DATA__` JSON island |
| kleinanzeigen.de | result cards (adapted from kleinanzeigen-radar, MIT) |
| eBay | `li.s-item` / `li.s-card` |

Every site parser has a generic fallback that finds product links with a price nearby, so small markup changes don't break everything. Requests are throttled per host, use browser TLS impersonation via `curl_cffi` when it's installed, and bot-check pages are detected and reported in the UI instead of being parsed as empty results.

**Caveats**
- Ricardo (Cloudflare) and sometimes Geizhals block datacenter IPs. Run this at home (NAS, Raspberry Pi, PC), not on a cloud VPS, for the best results.
- Scraping may conflict with some sites' terms of use. The default interval (2 h) and per-host delays keep the load at "one person browsing" level. Keep it that way.
- Price history starts when tracking starts. Geizhals/Toppreise history charts are not imported.
- Currency conversion between EUR/CHF uses a fixed rough rate (`FX_EUR`) for comparison only.

## Architecture

```
app/
  main.py         FastAPI: JSON API, SSE, static UI, APScheduler worker
  research.py     AI candidates → verify shop links → comparison sites → search backend
  chat.py         review chat per item (context, history, one-click actions)
  search.py       search backend (SearXNG / Brave / SerpAPI), product-page discovery + verification
  tracker.py      periodic re-check, second-hand scan, AI listing filter, advice
  sales.py        sale radar: scan sale pages, AI relevance rating, grouped alerts
  store.py        offers / price points / alert rules (dedup 24h)
  pricing.py      stats, FX normalisation, buy/wait heuristic
  ai.py           provider switch (OpenRouter / Claude Code) + prompts
  claude_code.py  headless Claude Code CLI backend (subscription)
  notify.py       Telegram + ntfy
  sources/        one module per site + generic JSON-LD extractor + sale-page parser
  static/         vanilla-JS single page app (no build step)
```

SQLite lives in `./data/shopper.db` (a mounted volume in Docker). See [NOTICE.md](NOTICE.md) for the FOSS projects that were researched and reused.
