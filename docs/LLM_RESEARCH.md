# LLM Platform and Model Research

Pricing and model details were checked on **27 November 2026** against the providers'
own pricing and documentation pages (sources at the end). Prices change often; re-check
before relying on them.

Every number in this document carries one of three labels:

- **[docs]**: taken from the provider's official pricing or model documentation
- **[measured]**: produced by `scripts/benchmark_models.py` against real websites
- **[estimated]**: calculated by me from the docs figures and measured prompt sizes

## 1. What the workload looks like

One analysis is a single LLM call. The input is a system prompt, the task prompt, the
cleaned website content and the JSON schema. The output is one JSON object of about
10,000 characters.

| Item | Size | Label |
|---|---|---|
| Prompt characters sent (system + task + content + schema), five real sites | 13,000 to 25,000 chars | measured |
| Cleaned website content (capped by `CONTENT_CHAR_BUDGET=16000`) | 3,700 to 16,000 chars | measured |
| JSON schema sent with each request | 6,300 chars | measured |
| Input tokens per analysis | ~4,000 to 7,000 (typical 6,000) | estimated, at about 4 chars/token for prose and 3 for JSON |
| Output tokens per analysis, including low-effort reasoning | ~3,000 to 5,000 (typical 4,000) | estimated |

The job needs reliable JSON-schema output, good reading of messy marketing copy, broad
world knowledge for competitors, and low cost per call. It does not need a huge
context window, because the content is capped.

## 2. Platform comparison

The **cost per analysis** column assumes 6,000 input and 4,000 output tokens
**[estimated]**.

| Provider | Model | Input / output per 1M tokens [docs] | Cost per analysis [estimated] | Context window [docs] | Structured JSON [docs] | Speed |
|---|---|---|---|---|---|---|
| Google | `gemini-3.5-flash-lite` | $0.30 / $2.50 | $0.012 | 1,048,576 | JSON schema (`response_json_schema`) | No published figure |
| Google | `gemini-3.8-flash` | $0.75 / $3.75 until 31 Dec 2026, then $1.50 / $7.50 | $0.020 (then $0.039) | 1,048,576 | JSON schema | No published figure |
| Google | `gemini-4-hydrogen` | $1.50 / $7.50 | $0.039 | 1M | JSON schema | No published figure |
| OpenAI | `gpt-6-luna` | $0.10 / $0.50 | $0.0026 | 1,050,000 | Strict JSON schema (Structured Outputs) | No published figure |
| OpenAI | `gpt-6.1-terra` | $1.00 / $5.00 | $0.026 | 1,050,000 | Strict JSON schema | No published figure |
| OpenAI | `gpt-6.1-sol` | $2.00 / $10.00 | $0.052 | 1,050,000 | Strict JSON schema | No published figure |
| Anthropic | `claude-haiku-5-5` | $0.10 / $0.50 (prompts up to 100K) | $0.0026 | 1M | Structured outputs (JSON schema) | "Fastest" in Anthropic's own comparison; no number |
| Anthropic | `claude-sonnet-5-5` | $2.00 / $10.00 | $0.052 | 1M | Structured outputs | "Fast"; no number |
| DeepSeek | `deepseek-flash` (V4.1 Flash) | $0.30 / $1.20 peak; $0.15 / $0.60 off-peak | $0.0066 peak, $0.0033 off-peak | 1M | JSON output mode (not schema-enforced) | No published figure |
| Groq | `openai/gpt-oss-120b` | $0.15 / $0.60 | $0.0033 | 131,072 | Strict JSON schema | ~500 tokens/s [docs] |
| Groq | `openai/gpt-oss-20b` | $0.075 / $0.30 | $0.0017 | 131,072 | Strict JSON schema | ~1,000 tokens/s [docs] |

Other pricing notes **[docs]**:

- **Discounts:** cached input is billed at about 10% of the normal input price on
  Google, OpenAI and Anthropic. Batch processing is half price on all three.
- **Gemini free tier:** the Gemini Flash models have a free tier that suits development
  and demos. Check Google's data-use terms for free-tier traffic before using it in
  production.
- **Model aliases:** from 1 December 2026, `gemini-2.5-flash` routes to
  `gemini-3.5-flash-lite`.

### Accuracy

No provider publishes a benchmark for this task: summarising a website into business,
SEO and audience insight. Model cards and leaderboards measure different things, so
none of the tables above makes an accuracy claim. Accuracy needs to be measured on
real sites (section 3).

## 3. Measured results

`scripts/benchmark_models.py` sends the same extracted content from five real sites to
each model that has an API key. The sites are python.org, basecamp.com, plausible.io,
pizzeriadelfina.com and tartinebakery.com.

For each run it records:

- latency, input tokens and output tokens, as reported by the API
- cost, using the prices above
- whether the JSON passed schema validation first time, or only after a repair
- two simple grounding checks: whether the brand name appears on the site, and whether
  services labelled as coming from the site are mentioned there

Raw results are saved to `docs/benchmark_results.json`.

<!-- BENCHMARK_TABLE_START -->
**Not run yet.** This section is filled in from `docs/benchmark_results.json` after
`python -m scripts.benchmark_models` has run with API keys set. Until then, every speed
and cost figure in this document is an estimate.
<!-- BENCHMARK_TABLE_END -->

The grounding checks are rough proxies. Judging insight quality, such as whether the
competitors are right or the SEO advice is useful, still means reading the outputs. All
outputs are kept in the results file for that purpose.

## 4. Recommendation

| Item | Recommendation |
|---|---|
| Primary model | **Google `gemini-3.5-flash-lite`** |
| Fallback model | **OpenAI `gpt-6-luna`**, a different vendor so one provider's outage does not stop the service |
| Tokens per analysis | ~6,000 input and ~4,000 output [estimated] |
| Cost per analysis | ~$0.012 on Gemini 3.5 Flash-Lite and ~$0.003 on GPT-6 Luna [estimated] |
| Expected response time | about 5 to 15 seconds for the LLM step, plus 1 to 2 seconds to fetch the site [estimated; see section 3 when measured] |
| Upgrade path for harder sites | `gemini-3.8-flash`, changed with one environment variable |

### Why this pairing

1. **Reliable structured output.** Both models accept the JSON schema natively. The
   service also validates every reply with Pydantic and does one repair retry, so a
   malformed reply rarely reaches users.
2. **Room to grow.** A 1M-token context is far more than the roughly 6,000-token
   prompt, so adding more pages later needs no model change.
3. **Cost.** Both cost about a cent or less per analysis. Gemini's free tier makes
   development and the live demo free.
4. **Resilience.** The fallback uses a different vendor, so one provider's outage or
   rate limit does not take the service down.

### The trade-off to resolve

At list price, GPT-6 Luna and Claude Haiku 5.5 cost about **4.5 times less** per
analysis than Gemini 3.5 Flash-Lite **[estimated]**. Gemini is the primary because of
its free tier and because the brief suggested it, not because it is the cheapest. If
the benchmark shows GPT-6 Luna matching Gemini on first-try validity and output
quality, make it the primary. That is a configuration change, not a code change:

```env
LLM_PROVIDER=openai
LLM_MODEL=gpt-6-luna
FALLBACK_PROVIDER=gemini
FALLBACK_MODEL=gemini-3.5-flash-lite
```

**Not chosen:**

- **DeepSeek:** cheaper than Gemini, but its JSON mode does not enforce the schema, so
  more replies would need repair.
- **Groq:** very fast. Hosting only open-weight models makes it the weakest option for
  competitor knowledge.
- **Anthropic:** Claude Haiku 5.5 is a strong candidate at the same price as GPT-6
  Luna. The provider interface (`LLMProvider` in `app/services/llm_service.py`) makes
  it a short class to add.

### Balancing accuracy, speed and cost

- Use the cheapest model that passes the benchmark as the primary.
- Keep reasoning effort at `low`. The task is mainly reading and summarising, and
  reasoning tokens are billed as output.
- Escalate to a larger model only when needed: when a site is unusually complex, or
  when the cheap model fails validation even after its repair attempt.

## 5. Cost optimisation

| Technique | How this project applies it |
|---|---|
| Clean content before sending it | Scripts, styles, SVG, iframes, cookie banners, hidden elements, nav and footer text are stripped. Only readable text is sent, never raw HTML (`website_extractor.py`). |
| Remove duplicates | Repeated lines are removed within each page and across pages. Duplicate JSON-LD blocks are merged. |
| Shorter prompts | Instructions are short and written once. The schema carries the field descriptions, so the prompt does not repeat them. |
| A hard input limit | `CONTENT_CHAR_BUDGET` caps the content. Metadata and headings come first, so truncation drops the least useful text. |
| One call, not five | All five sections come from one structured call. The prompt and site content are sent once, not once per section. |
| The right model for the task | A small model handles the whole job. A larger model is an environment-variable change, used only if quality requires it. |
| Deterministic work stays out of the LLM | URL checks, page discovery, contact extraction, competitor de-duplication and labelling, and length checks are all done in code. |
| No unnecessary repeat calls | Results are cached per normalised URL (`CACHE_TTL_SECONDS`). Identical requests arriving at the same time share one LLM call. Failures are not cached. |
| Retry only when it can help | Only rate limits, server errors and timeouts are retried, with backoff. Authentication and bad-request errors fail fast. There is at most one repair attempt per provider. |
| Limit token use | Reasoning effort is `low`, output is capped (`LLM_MAX_OUTPUT_TOKENS`) and temperature is low. |
| Provider discounts (next step) | Keep the system prompt and schema as a fixed prefix so automatic prompt caching can apply. Use batch APIs at half price for bulk, non-interactive analysis. |

## Sources

Checked 27 November 2026.

- Google: https://ai.google.dev/gemini-api/docs/pricing (now redirects to https://aistudio.google.com/docs/pricing), https://aistudio.google.com/docs/models, https://aistudio.google.com/docs/structured-output
- OpenAI: https://developers.openai.com/api/docs/pricing, https://developers.openai.com/api/docs/models, https://developers.openai.com/api/docs/models/gpt-6-luna, https://developers.openai.com/api/docs/guides/structured-outputs
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing, https://platform.claude.com/docs/en/about-claude/models/overview, https://platform.claude.com/docs/en/build-with-claude/structured-outputs
- DeepSeek: https://api-docs.deepseek.com/quick_start/pricing
- Groq: https://console.groq.com/docs/models, https://console.groq.com/docs/structured-outputs
