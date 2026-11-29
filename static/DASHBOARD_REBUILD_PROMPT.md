# ICYCACHE DASHBOARD — COMPLETE REBUILD BRIEF

## CONTEXT

I am Malik, a senior engineer and the creator of **IcyCache** — an open-source LLM cache proxy (MIT license) that sits between AI agents and upstream LLM providers, caching responses to save tokens, time, and money. IcyCache also does request normalization, token saving, MCP tool caching, and (newly) smart routing with fallback/retry/dedup.

I had an AI agent try to build a professional dashboard for this project. **It failed miserably.** Multiple iterations produced broken charts, empty panels, misaligned layouts, amateur-looking UI, and a generally embarrassing result. I am frustrated and angry because I asked for a professional, premium-quality dashboard and got something that looks like a student's first web project. The current dashboard has:

- **Massive empty spaces** where charts should be
- **Broken radar charts** with data clustered at the center, unreadable
- **Empty "Model Breakdown" card** — literally a blank grey box
- **Cut-off donut charts** with legends missing
- **Misaligned card grid** — no coherent layout
- **Inconsistent badge styles** in the sidebar
- **A "dock" that looks like a mobile nav bar** pasted into a desktop interface
- **Low contrast text** and no cohesive typographic system
- **No real data binding** in many panels — placeholder or missing data

I need you to **completely rewrite `dashboard.html`** as a single self-contained file (no external CSS/JS files except CDN) that is genuinely professional, premium, and production-ready. No hacks, no shortcuts, no placeholder data.

---

## PROJECT LOCATION & FILES

All files are on a Windows machine. The project root is `D:\IcyCache`.

### Key files you need to know about:

| File | Purpose |
|------|---------|
| `D:\IcyCache\static\dashboard.html` | **THE FILE YOU ARE REWRITING.** Currently 556 lines, ~77KB. Single HTML file with inline CSS + JS. Uses ECharts (loaded via CDN from cdn.jsdelivr.net). |
| `D:\IcyCache\src\server.py` | FastAPI backend (1584 lines). Serves the dashboard at `GET /dashboard`. All API endpoints listed below. |
| `D:\IcyCache\config\icycache.gateway.json` | Full config: upstreams, cache settings, routing config, MCP gateway, tool cache. |
| `D:\IcyCache\src\icy_router.py` | Phase 2 Smart Router — complexity classification + cost/latency/health scoring. |
| `D:\IcyCache\src\icy_health.py` | Phase 2 Health Tracker — circuit breaker (CLOSED/OPEN/HALF_OPEN) per upstream. |
| `D:\IcyCache\src\icy_dedup.py` | Phase 2 Dedup Manager — in-flight request coalescing. |
| `D:\IcyCache\src\icy_fallback.py` | Phase 2 Fallback — retry with exponential backoff + fallback chain builder. |
| `D:\IcyCache\src\icy_complexity.py` | Phase 2 Complexity Classifier — SIMPLE/MEDIUM/COMPLEX scoring. |
| `D:\IcyCache\src\icy_cache_store.py` | Cache store — SQLite-backed, stores cached LLM responses. |
| `D:\IcyCache\src\icy_metrics.py` | Prometheus-compatible metrics. |
| `D:\IcyCache\static/three.min.js` | Three.js (local copy) — used for WebGL background. |
| `D:\IcyCache\static/chart.umd.min.js` | ECharts UMD (local copy) — if CDN fails. |

### Backup files (DO NOT touch, for reference only):
There are 17 `.bak` files in `D:\IcyCache\static\` representing previous failed attempts. **Ignore them all.**

---

## API ENDPOINTS (all return JSON unless noted)

The dashboard must use these real endpoints. Base URL: `http://127.0.0.1:8080`.

### Core stats:

**GET /health**
```json
{
  "status": "healthy",
  "service": "IcyCache",
  "project_root": "D:\\IcyCache",
  "cache_stats": {
    "total_entries": 42,
    "total_hits": 87,
    "by_provider": {"omniroute": 20, "kilo": 15, "nvidia": 7},
    "by_model": {"hermes-free": 30, "llama-3.1-8b": 12},
    "db_path": "D:\\IcyCache\\db\\cache.db"
  },
  "upstreams": ["omniroute", "lmstudio", "ollama", "nvidia", "groq", "cerebras", "kilo", "nous", "vertex", ...],
  "default_upstream": "omniroute"
}
```

**GET /api/dashboard-stats**
```json
{
  "stats": {
    "total_entries": 42,
    "total_hits": 87,
    "by_provider": {"omniroute": 20, "kilo": 15},
    "by_model": {"hermes-free": 30}
  },
  "target_provider": "omniroute",
  "prompts": [
    {"hash": "a1b2c3d4...", "model": "hermes-free", "normalized_prompt": "What is...", "access_count": 3, "created_at": "2026-11-23 20:00:00"}
  ],
  "upstreams": ["omniroute", "lmstudio", "kilo", ...]
}
```

**GET /api/metrics**
Returns aggregated metrics from the SQLite events table:
```json
{
  "total_requests": 150,
  "hits": 87,
  "misses": 42,
  "bypass": 21,
  "hit_rate": 58.0,
  "by_provider": {"omniroute": {"requests": 100, "hits": 60, "tokens_saved": 50000, "tokens_spent": 20000, "latency_avg_ms": 850}},
  "by_model": {"hermes-free": {"requests": 80, "hits": 50, ...}},
  "one_shot": {"count": 120, "hit_rate": 60.0},
  "agentic": {"count": 30, "hit_rate": 53.3}
}
```

**GET /api/metrics/series?bucket=5&hours=24**
Time series data (for line/area charts):
```json
{
  "points": [
    {"t": "2026-11-23 20:00", "hits": 5, "misses": 2, "bypass": 1, "saved": 1200, "spent": 800}
  ]
}
```
The `bucket` parameter accepts: `"min"` (per-minute), `"5"` (per-5-min), `"hour"` (per-hour). Default is `"hour"`.

**GET /api/routing** (Phase 2)
```json
{
  "routing": {
    "enabled": true,
    "mode": "auto",
    "weights": {"cost": 0.4, "latency": 0.3, "health": 0.2, "capacity": 0.1},
    "model_groups": {
      "SIMPLE": ["omniroute", "lmstudio", "llm7io", "ollama"],
      "MEDIUM": ["omniroute", "groq", "cerebras", "nvidia", "kilo"],
      "COMPLEX": ["omniroute", "nous", "vertex", "groq"]
    },
    "health": {
      "omniroute": {"state": "closed", "health_score": 1.0, "successes": 45, "failures": 0, "avg_latency_ms": 850, "cooldown_remaining_s": null},
      "kilo": {"state": "closed", "health_score": 1.0, "successes": 12, "failures": 0, "avg_latency_ms": 1200, "cooldown_remaining_s": null}
    }
  },
  "dedup": {"dedup_total": 3, "inflight": 0},
  "fallback": {
    "retryable_status": [429, 500, 502, 503, 504],
    "max_retries_per_upstream": 2,
    "max_fallbacks": 3,
    "backoff_base_s": 1.0,
    "backoff_max_s": 8.0
  }
}
```

**GET /api/status**
Upstream connectivity status (TCP probe):
```json
{
  "mcp": {"alive": true, "latency_ms": 2},
  "upstreams": {
    "omniroute": {"alive": true, "latency_ms": 3},
    "lmstudio": {"alive": true, "latency_ms": 1},
    "kilo": {"alive": false, "latency_ms": null}
  }
}
```

**GET /api/tools**
List of proxied MCP tool servers.

**GET /api/tools/stats**
Tool cache statistics.

**GET /api/agent-events?limit=50**
Recent agent events (HIT, MISS, BYPASS, etc.)

**POST /api/cache-clear** (header: `X-IcyCache-Confirm: FORCE_DELETE`)
Clears the cache. Returns `{"cleared": N}`.

**GET /api/live** (SSE)
Server-Sent Events stream — pushes `{metrics, series}` on every new event (sub-second latency). Use this for live updates instead of polling.

**GET /metrics**
Prometheus text format (for scraping, not for the dashboard directly).

---

## UPSTREAMS (19 configured)

| Name | Base URL | Kind | Cost Tier |
|------|----------|------|-----------|
| omniroute | http://localhost:20128 | openai | Free (router) |
| lmstudio | http://localhost:1234 | openai | Free (local) |
| ollama | http://localhost:11434 | openai | Free (local) |
| nvidia | https://integrate.api.nvidia.com/v1 | openai | Free |
| groq | https://api.groq.com/openai/v1 | openai | Free |
| cerebras | https://api.cerebras.ai/v1 | openai | Free |
| openrouter | https://openrouter.ai/api/v1 | openai | Free/Paid |
| kilo | https://ai-gateway.kilo.ai/api/v1 | openai | Free |
| nous | https://inference-api.nousresearch.com/v1 | openai | Free |
| copilot | https://api.githubcopilot.com | openai | Free |
| ai-gateway | https://ai-gateway.vercel.sh/v1 | openai | Free |
| huggingface | https://router.huggingface.co/v1 | openai | Free |
| google-aistudio | https://generativelanguage.googleapis.com/v1beta/openai | openai | Free |
| llm7io | https://api.llm7.io/v1 | openai | Free |
| mistral | https://api.mistral.ai/v1 | openai | Free/Paid |
| cloudflare | https://api.cloudflare.com/... | openai | Free |
| ollama-cloud | https://ollama.com/v1 | openai | Free |
| vertex | https://aiplatform.googleapis.com/... | openai | Free |
| openai | https://api.openai.com | openai | Paid |
| anthropic | https://api.anthropic.com | anthropic | Paid |

---

## ROUTING CONFIG (Phase 2)

- **Mode**: `auto` (complexity-based routing)
- **Scoring weights**: cost=0.40, latency=0.30, health=0.20, capacity=0.10
- **Circuit breaker**: 3 consecutive failures → OPEN → 30s cooldown → HALF_OPEN
- **Retry**: 429/500/502/503/504, exponential backoff 1s→2s→4s, max 2 retries per upstream
- **Fallback**: max 3 upstreams in chain, same-kind only (openai→openai)
- **Dedup**: max 256 in-flight requests, coalesces identical concurrent requests

**Model groups** (complexity → preferred upstreams):
- SIMPLE: omniroute, lmstudio, llm7io, ollama
- MEDIUM: omniroute, groq, cerebras, nvidia, kilo
- COMPLEX: omniroute, nous, vertex, groq

---

## WHAT I WANT: A PROFESSIONAL, PREMIUM DASHBOARD

### Design language:
- **Dark theme** with deep navy/black gradient background (#080B16 → #0D1224)
- **Glassmorphism** panels: `backdrop-filter: blur(20px)`, `background: rgba(255,255,255,0.04)`, `border: 1px solid rgba(255,255,255,0.08)`, `border-radius: 20px`
- **Accent colors**: Cyan #22D3EE, Green #34D399, Amber #FBBF24, Red #FB7185, Purple #A78BFA, Pink #F472B6
- **Typography**: System font stack or Inter, JetBrains Mono for numbers/code. Large readable KPI numbers.
- **Premium feel**: Generous spacing, clear hierarchy, smooth animations, no crowding

### Layout requirements:
1. **Left sidebar** (240px, collapsible): Navigation with icons + labels. Sections: Overview, Cache, Models, Token Savings, Latency, Tools, Ledger, Routing. Active state with accent border.
2. **Main content area**: Scrollable, with proper grid layout.
3. **Dock** (bottom-center, floating): Quick actions (Refresh, Clear Cache, Export, Routing, Config). Glassmorphism pill. Icons only, tooltips on hover. **Must look like a desktop dock, NOT a mobile nav bar.**
4. **Side panel** (right, slide-in, 360px): Routing configuration — mode toggle, scoring weights with visual bars, model groups with chips, per-provider health bars, fallback config. Opens via a button in the topbar.
5. **Island notification** (top-right, floating): Auto-dismissing toast notifications (5s). Types: info (cyan), warn (amber), error (red), success (green). Progress bar at bottom. **Must look like Apple Dynamic Island, not a crude alert.**

### Views (each is a section shown when nav item clicked):

**1. Overview** (default):
- 4 KPI tiles in a row: Cache Entries, Hit Rate, Tokens Saved, Avg Latency — each with large number, label, icon, sub-text, glow effect
- 2 charts side by side: Hit Rate Over Time (line/area), Cache Size by Provider (donut)
- Provider Performance table: provider, requests, hits, hit rate, tokens saved, avg latency, status dot

**2. Cache**:
- KPI tiles: Total Entries, Total Hits, Total Misses, Total Bypass
- Charts: Cache Hits vs Misses Over Time (stacked area), Cache Entry Growth (line)
- Recent Cache Entries table: hash, model, prompt preview, access count, created date

**3. Models**:
- KPI tiles: Total Models, Most Used Model, Cache Efficiency, Total Tokens
- Charts: Model Usage Distribution (horizontal bar), Provider Radar (properly scaled, readable), Model Performance Comparison (grouped bar)
- Model breakdown table: model, provider, requests, hits, hit rate, tokens saved

**4. Token Savings**:
- KPI tiles: Total Saved, Total Spent, Net Savings, Save Ratio
- Charts: Token Savings Over Time (area), Savings by Provider (bar), Savings Distribution (donut)
- Ledger table: timestamp, provider, input tokens, output tokens, saved, spent, status

**5. Latency**:
- KPI tiles: Avg Latency, P50, P95, P99
- Charts: Latency Distribution (histogram), Latency Over Time (line), Latency by Provider (bar)
- Latency percentiles table

**6. Tools** (MCP tool cache):
- KPI tiles: Total Tools, Cached Tools, Tool Cache Size, Hit Rate
- Tool cache table: server, tool name, cache status, TTL, size

**7. Ledger**:
- Full transaction log table with sortable columns
- Export button

**8. Routing** (Phase 2):
- 4 KPI tiles: Routing Mode (AUTO), Healthy Upstreams (5/5), Open Circuits (0), Dedup Coalesced (N)
- Charts: Complexity Distribution (donut: SIMPLE/MEDIUM/COMPLEX), Provider Health Scores (bar, 0-100%), Routing Decisions Timeline (line, fallback events), Model Groups Sankey (complexity → providers flow)
- Circuit Breaker table: upstream, state (CLOSED/OPEN/HALF_OPEN), successes, failures, health %, avg latency, cooldown remaining
- This is the NEW view — it must showcase the Phase 2 features clearly

### Data binding:
- All data must come from the real API endpoints listed above
- Auto-refresh every 5 seconds (or use SSE via `/api/live`)
- Charts must resize on window resize and when switching views
- No placeholder data — if an endpoint returns empty, show "No data yet" gracefully
- Numbers must be formatted (e.g., 12,345 not 12345; 85.2% not 0.852; 1.2s not 1200ms for large values)

### Technical requirements:
- **Single file**: `dashboard.html` — all CSS and JS inline. Only external deps: ECharts CDN + Three.js (optional for background).
- **ECharts only** for charts (already loaded via CDN: `https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.umd.min.js`). No Chart.js, no D3, no other libraries.
- Must work in Chrome/Edge at 1280px+ width
- No build step, no npm, no bundler — just open the file in a browser
- Proper error handling: if an API call fails, show a toast (island notification), don't crash the page
- The `nav()` function must properly show/hide views and resize charts after transition
- All functions must be defined before use (no hoisting issues)

### What NOT to do (mistakes the previous AI made):
- DO NOT leave empty cards or panels with no content
- DO NOT use radar charts where data clusters at the center — use bar charts or proper radar scaling
- DO NOT make the dock look like a mobile nav bar — it's a desktop floating dock
- DO NOT use inconsistent badge styles
- DO NOT make the sidebar take 25% of screen width
- DO NOT show placeholder/fake data
- DO NOT leave massive empty spaces
- DO NOT make charts with 0 width (ensure proper container sizing + resize on view switch)
- DO NOT use inline styles for everything — use CSS classes
- DO NOT forget to close HTML divs properly

---

## CONFIG FILE (for reference)

The full config is at `D:\IcyCache\config\icycache.gateway.json`. Key sections:

```json
{
  "proxy": {"host": "127.0.0.1", "port": 8080, "timeout": 120},
  "gateway": {"default_upstream": "omniroute", "sticky_upstream": true},
  "upstreams": { /* 19 upstreams listed above */ },
  "cache": {"db_path": "db/cache.db", "max_entries": 50000, "ttl_seconds": 604800},
  "routing": {
    "enabled": true, "mode": "auto",
    "failure_threshold": 3, "cooldown_s": 30.0, "dedup_max": 256,
    "model_groups": {"SIMPLE": [...], "MEDIUM": [...], "COMPLEX": [...]},
    "weights": {"cost": 0.4, "latency": 0.3, "health": 0.2, "capacity": 0.1},
    "cost_per_upstream": { /* 0.0 for free, 1.0 for paid */ }
  },
  "token_saver": {"enabled": true, "compress_tools": true, "max_tool_desc_len": 150},
  "loop_guard": {"enabled": true, "window_seconds": 300}
}
```

---

## HOW TO TEST

1. Start the server: `cd D:\IcyCache && python -m uvicorn src.server:app --host 127.0.0.1 --port 8080`
2. Open: `http://127.0.0.1:8080/dashboard`
3. The dashboard should load with real data from the API
4. Navigate between all 8 views — each must have real charts and data
5. Open the side panel — routing config should display
6. The dock should be visible and functional
7. Island notifications should appear when actions are taken (clear cache, mode change, etc.)
8. Resize the browser — charts must resize properly

---

## DELIVERABLE

A single `dashboard.html` file that I can drop into `D:\IcyCache\static\dashboard.html` and it just works. Professional, premium, production-ready. No excuses.
