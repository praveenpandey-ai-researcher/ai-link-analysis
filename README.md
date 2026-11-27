# AI Website Link Analysis API

A FastAPI service that reads a public website and returns a structured business analysis
in five sections:

1. Competitor comparison
2. Top 5 target search queries
3. SEO improvements
4. Top 5 services
5. Target audience

```
POST /link-analysis   {"url": "https://example.com"}
```

- **Live demo:** https://ai-link-analysis-n0v8.onrender.com (free plan: the first request after it has been idle can take about 50 s)
- **API docs:** https://ai-link-analysis-n0v8.onrender.com/docs
- **Endpoint:** `POST https://ai-link-analysis-n0v8.onrender.com/link-analysis`
- **LLM research:** [docs/LLM_RESEARCH.md](docs/LLM_RESEARCH.md)

## How it works

```
request ─► validate URL ─► fetch site ─► extract & clean ─► LLM (one structured call) ─► validate ─► post-process ─► JSON
              │               │                │                     │                         │
       SSRF checks:     every redirect   meta, OG, JSON-LD,    Gemini primary,             drop brand from
       scheme, creds,   re-validated;    headings, nav, text;  OpenAI fallback;            competitors, de-dupe,
       ports, private   IP re-checked    + up to 3 key pages   schema-constrained output,  label by evidence;
       IP ranges        at connect time  (about, services…)    1 repair retry              cache by URL
```

| Step | Module | What it does |
|---|---|---|
| Validation | `app/utils/validators.py` | Normalises the URL and rejects non-http(s) schemes, credentials, unusual ports and internal host names. Resolves DNS and refuses private, loopback, link-local, multicast, reserved, unspecified and cloud metadata addresses (IPv4, IPv6 and IPv4 embedded in IPv6). |
| Fetching | `app/utils/http_client.py` | Follows redirects manually (up to 5), validating each one. The connection pool re-resolves and re-checks the IP when it connects, which blocks DNS rebinding. Applies timeouts, a 2 MB body limit and a content-type check. Proxy environment variables are ignored. |
| Extraction | `app/services/website_extractor.py` | Extracts the title, meta tags, Open Graph tags, canonical URL, language, h1 to h3, nav links, JSON-LD organisation and product data, emails, phone numbers, addresses and social links. Strips scripts, styles, cookie banners, hidden elements and footer boilerplate, and removes duplicate lines. Fetches up to 3 key internal pages at the same time. Builds an LLM input within a size limit, with metadata first. |
| Analysis | `app/services/llm_service.py`, `app/prompts.py` | Makes one call that returns all five sections, using each provider's JSON-schema mode with a schema generated from the Pydantic models. Retries rate limits and server errors with backoff. Validates the reply, makes one repair attempt that feeds the errors back, then falls back to the second provider. |
| Post-processing | `app/services/competitor_service.py` | Removes the brand itself and duplicate competitors. Sets `source` to `website_content` only if the competitor's name actually appears on the site; otherwise it is `ai_suggested`. |
| API | `app/main.py`, `app/services/analysis_service.py` | Adds a TTL cache keyed by normalised URL; identical requests in flight share one result. Also handles request IDs, JSON logs, CORS and a consistent error format. |

## Setup

Requires Python 3.11 or later.

```bash
git clone https://github.com/praveenpandey-ai-researcher/ai-link-analysis.git
cd ai-link-analysis
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then add GEMINI_API_KEY and/or OPENAI_API_KEY
uvicorn app.main:app --host 0.0.0.0 --port 4000
```

Open http://localhost:4000/docs.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` / `LLM_MODEL` | `gemini` / `gemini-3.5-flash-lite` | Primary model |
| `FALLBACK_PROVIDER` / `FALLBACK_MODEL` | `openai` / `gpt-6-luna` | Used if the primary fails |
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | none | A provider without a key is skipped |
| `LLM_TEMPERATURE` | `0.2` | Sampling temperature (Gemini) |
| `LLM_REASONING_EFFORT` | `low` | Thinking or reasoning effort |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | `60`, `2` | Per-call timeout and retries for transient errors |
| `LLM_MAX_OUTPUT_TOKENS` | `8000` | Output limit |
| `FETCH_TIMEOUT_SECONDS`, `FETCH_MAX_BYTES`, `FETCH_MAX_REDIRECTS` | `10`, `2000000`, `5` | Website fetch limits |
| `FETCH_EXTRA_PAGES` | `3` | Internal pages to fetch alongside the homepage (0 to 3) |
| `CONTENT_CHAR_BUDGET` | `16000` | Maximum characters of site content sent to the LLM |
| `ALLOW_NONSTANDARD_PORTS` | `false` | Allow ports other than 80 and 443 |
| `CACHE_TTL_SECONDS`, `CACHE_MAX_ENTRIES` | `3600`, `256` | Result cache (0 disables it) |
| `CORS_ORIGINS` | `*` | Comma-separated list of allowed origins |

## Usage

**curl**

```bash
curl -X POST http://localhost:4000/link-analysis \
  -H "Content-Type: application/json" \
  -d '{"url": "https://www.python.org"}'
```

**Python**

```python
import httpx

response = httpx.post(
    "http://localhost:4000/link-analysis",
    json={"url": "https://www.python.org"},
    timeout=90,
)
print(response.json())
```

### Response shape

Two complete real responses, both generated by Gemini 3.5 Flash-Lite, are saved:

- [docs/sample_response.json](docs/sample_response.json): python.org. HTTP 200 in
  8.1 s, 1 LLM call, 1,892 input and 2,691 output tokens.
- [docs/sample_response_small_business.json](docs/sample_response_small_business.json):
  tartinebakery.com, a local bakery. HTTP 200 in 8.4 s.

An excerpt from the bakery response:

```json
"brand": { "name": "Tartine Bakery", "category": "Artisanal Bakery & Cafe", "summary": "Tartine Bakery is an iconic San Francisco-based artisanal bakery ..." },
"competitors": [
  { "name": "Boudin Bakery", "source": "ai_suggested", "confidence": "high", "main_service": "Sourdough bread and bakery cafe meals" },
  { "name": "Arsicault Bakery", "source": "ai_suggested", "confidence": "medium", "main_service": "French pastries and croissants" }
],
"recommended_title": "Tartine Bakery | Artisanal Bread, Pastries & Cakes",
"meta_description": "Experience Tartine Bakery for iconic country loaves, artisanal pastries, and special order cakes. Visit our locations in SF and LA or order nationwide.",
"geographic_focus": "San Francisco Bay Area, Los Angeles, and nationwide via shipping"
```

The full structure is:

```jsonc
{
  "success": true,
  "website": "https://www.python.org/",
  "brand": { "name": "...", "category": "...", "summary": "..." },
  "analysis": {
    "competitor_analysis": {
      "brand_overview": "...", "main_category": "...", "main_products_services": [],
      "competitors": [{ "name": "...", "website": null, "main_service": "...", "target_market": "...",
                        "strengths": [], "weaknesses": [], "source": "ai_suggested", "confidence": "medium" }],
      "comparison_table": [{ "attribute": "Brand Name", "your_brand": "...", "competitor": "..." }],
      "strengths": [], "opportunities": []
    },
    "target_search_queries": [{ "query": "...", "platforms": ["Google", "LinkedIn"], "intent": "...",
                                "business_relevance": "...", "target_audience": "..." }],
    "search_volume_note": "Search volumes and rankings are not included. ...",
    "seo_improvements": {
      "primary_keyword": "...", "secondary_keywords": [], "long_tail_keywords": [], "business_keywords": [],
      "recommended_title": "...", "title_structure": "...", "meta_description": "...",
      "supporting_content": [{ "type": "faq", "title": "...", "reason": "..." }]
    },
    "top_services": [{ "name": "...", "description": "...", "target_industry": "...", "target_customer": "...",
                       "main_benefit": "...", "source": "website_content" }],
    "target_audience": {
      "primary_audience": [], "secondary_audience": [], "industries": [], "business_types": [],
      "customer_profiles": [], "geographic_focus": null, "customer_needs": [], "interests": [],
      "marketing_segments": [{ "segment": "...", "business_type": "...", "requirement": "..." }]
    }
  },
  "meta": { "provider": "gemini", "model": "gemini-3.5-flash-lite", "tokens_in": 0, "tokens_out": 0,
            "latency_ms": 0, "llm_calls": 1, "cached": false, "pages_analysed": [], "content_chars": 0 }
}
```

How the response avoids presenting guesses as facts:

- **Competitors** have a `source` and a `confidence`. A competitor is marked
  `website_content` only when its name is found in the site's own text; otherwise it
  is `ai_suggested`.
- **Services** are labelled `website_content`, or `inferred` when the model
  recommended them.
- **Search volumes and rankings** are never returned, and `search_volume_note` says why.

### Errors

Every error uses the same shape, and every response carries an `X-Request-ID` header.

```json
{ "success": false, "error": { "code": "blocked_address", "message": "The URL points to a private or restricted network address." }, "request_id": "3f2c9a1e..." }
```

| HTTP | `error.code` | When |
|---|---|---|
| 400 | `blocked_address` | The URL resolves to a private, loopback, link-local, metadata or other restricted address |
| 422 | `invalid_url` | Malformed URL, wrong scheme, credentials in the URL or a non-standard port |
| 422 | `invalid_request` | The request body is missing or invalid |
| 422 | `unsupported_content` | The URL is not an HTML page |
| 422 | `empty_page` | No readable text, for example an app rendered only by JavaScript |
| 502 | `site_unreachable` | DNS failure, refused connection or too many redirects |
| 502 | `site_error_status` | The site returned an HTTP 4xx or 5xx error |
| 502 | `site_blocked` | The site refused automated access (401, 403, 429, or a Cloudflare challenge) |
| 503 | `llm_unavailable` | No provider configured, or every provider failed |
| 504 | `site_timeout` | The site did not respond in time |

## Security notes

- **SSRF protection** works in two layers:
  1. Every URL and every redirect target is validated before it is requested.
  2. A custom network backend re-resolves the host and checks the IP at connect time,
     then connects to that vetted IP. TLS still verifies the real host name.

  Together these block direct private IPs, shorthand IP forms such as `127.1`,
  IPv4-mapped and NAT64 IPv6 addresses, redirects to internal hosts, and DNS
  rebinding.
- **Credentials** are read from environment variables only. `.env` is git-ignored and
  keys are held as `SecretStr` values. Error messages to clients never include
  provider details.
- **Prompt injection:** the prompt marks the website text as data and tells the model
  to ignore instructions inside it. The output must also match a strict schema.

## Tests

```bash
pytest -q
```

The suite has 127 tests and needs no network access or API keys. DNS is faked, websites
are mocked with `respx` and the LLM is a scripted provider. It covers:

- URL and SSRF validation, including redirects and DNS rebinding
- extraction from realistic HTML
- block-page detection
- schema rules
- repair and fallback logic
- the endpoint's success and error paths
- caching, including requests arriving at the same time

## LLM choice (summary)

| | Model | Cost per analysis | LLM latency | Valid JSON first time |
|---|---|---|---|---|
| Primary | Google `gemini-3.5-flash-lite` | **$0.0076 (measured)** | **7.3 s median (measured)** | **5 of 5 real sites (measured)** |
| Fallback | OpenAI `gpt-6-luna` | ~$0.0016 (estimated from list price) | not measured | not measured |

The benchmark also showed why a fallback from another vendor matters. On the test
day, Gemini 3.8 Flash returned 503 ("high demand") and then hit its free-tier daily
limit, so it produced no results.

[docs/LLM_RESEARCH.md](docs/LLM_RESEARCH.md) covers the full comparison: 11 models
across Google, OpenAI, Anthropic, DeepSeek and Groq, with prices from the providers'
own pages, token estimates, a cost-optimisation checklist and the trade-off behind
the choice.

`scripts/benchmark_models.py` runs five real websites through each model that has an
API key. It records measured latency, tokens, cost and schema-validity rates in
`docs/benchmark_results.json`.

```bash
python -m scripts.benchmark_models
```

## Deployment (Render)

The repository includes a `Dockerfile` and a `render.yaml` blueprint.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/praveenpandey-ai-researcher/ai-link-analysis)

1. Push the repository to GitHub.
2. In Render, choose **New → Blueprint** and select the repository. Render reads
   `render.yaml`.
3. Set `GEMINI_API_KEY` and/or `OPENAI_API_KEY` when prompted. They are marked
   `sync: false`, so they never live in the repository.
4. Deploy. The health check is `/health`, and the API is at
   `https://<service>.onrender.com/link-analysis`, with docs at `/docs`.

The container listens on `$PORT`, which Render sets. To run it locally:
`docker build -t link-analysis . && docker run -p 4000:4000 --env-file .env link-analysis`.

## Screenshots

See [docs/screenshots/](docs/screenshots/).

## Project structure

```
app/
  main.py                 FastAPI app, middleware, error handlers, routes
  config.py               settings from environment variables
  schemas.py              request, response and LLM output models
  prompts.py              system, analysis and repair prompts
  exceptions.py           typed errors mapped to HTTP codes
  logging_config.py       JSON logs with request IDs
  services/
    website_extractor.py  fetching, cleaning and structuring site content
    llm_service.py        provider interface, Gemini and OpenAI, retries, repair, fallback
    analysis_service.py   the request pipeline and cache
    competitor_service.py competitor clean-up and evidence-based labelling
  utils/
    validators.py         URL normalisation and IP checks
    http_client.py        SSRF-safe HTTP client and redirect handling
    cache.py              TTL and LRU cache that merges identical in-flight requests
scripts/benchmark_models.py
tests/
docs/
```
