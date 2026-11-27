# LLM Platform and Model Research

Pricing and model details were checked on **27 November 2026** against the providers'
own pricing and documentation pages (sources at the end). Prices change often; re-check
before relying on them.

Every number in this document carries one of three labels:

- **[docs]**: taken from the provider's official pricing or model documentation
- **[measured]**: produced by `scripts/benchmark_models.py` against real websites (raw
  data in [benchmark_results.json](benchmark_results.json))
- **[estimated]**: calculated by me from the docs figures and the measured token counts

## 1. What the workload looks like

One analysis is a single LLM call. The input is a system prompt, the task prompt, the
cleaned website content and the JSON schema. The output is one JSON object covering all
five sections.

| Item | Value | Label |
|---|---|---|
| Cleaned website content per site (capped by `CONTENT_CHAR_BUDGET=16000`) | 3,700 to 16,000 chars | measured |
| Input tokens per analysis (Gemini 3.5 Flash-Lite, five sites) | 1,638 to 4,461; average 2,481 | measured |
| Output tokens per analysis, including thinking | 2,633 to 2,885; average 2,732 | measured |

Output costs more than input here. Output tokens are priced 5 to 8 times higher, so
the cost of an analysis is driven mainly by the size of the JSON reply, not by the size
of the website.

## 2. Platform comparison

The **cost per analysis** column applies each model's list price to the measured
averages: 2,500 input and 2,750 output tokens **[estimated]**. Other models' tokenizers
and reasoning behaviour will shift these figures somewhat.

| Provider | Model | Input / output per 1M tokens [docs] | Cost per analysis | Context window [docs] | Structured JSON [docs] | Speed |
|---|---|---|---|---|---|---|
| Google | `gemini-3.5-flash-lite` | $0.30 / $2.50 | **$0.0076 [measured]** | 1,048,576 | JSON schema (`response_json_schema`) | **7.3 s median [measured]** |
| Google | `gemini-3.8-flash` | $0.75 / $3.75 until 31 Dec 2026, then $1.50 / $7.50 | $0.012 (then $0.024) | 1,048,576 | JSON schema | Not measured (see section 3) |
| Google | `gemini-4-hydrogen` | $1.50 / $7.50 | $0.024 | 1M | JSON schema | No published figure |
| OpenAI | `gpt-6-luna` | $0.10 / $0.50 | $0.0016 | 1,050,000 | Strict JSON schema (Structured Outputs) | No published figure |
| OpenAI | `gpt-6.1-terra` | $1.00 / $5.00 | $0.016 | 1,050,000 | Strict JSON schema | No published figure |
| OpenAI | `gpt-6.1-sol` | $2.00 / $10.00 | $0.033 | 1,050,000 | Strict JSON schema | No published figure |
| Anthropic | `claude-haiku-5-5` | $0.10 / $0.50 (prompts up to 100K) | $0.0016 | 1M | Structured outputs (JSON schema) | "Fastest" in Anthropic's own comparison; no number |
| Anthropic | `claude-sonnet-5-5` | $2.00 / $10.00 | $0.033 | 1M | Structured outputs | "Fast"; no number |
| DeepSeek | `deepseek-flash` (V4.1 Flash) | $0.30 / $1.20 peak; $0.15 / $0.60 off-peak | $0.0041 peak, $0.0020 off-peak | 1M | JSON output mode (not schema-enforced) | No published figure |
| Groq | `openai/gpt-oss-120b` | $0.15 / $0.60 | $0.0020 | 131,072 | Strict JSON schema | ~500 tokens/s [docs] |
| Groq | `openai/gpt-oss-20b` | $0.075 / $0.30 | $0.0010 | 131,072 | Strict JSON schema | ~1,000 tokens/s [docs] |

Other pricing notes **[docs]**:

- **Discounts:** cached input is billed at about 10% of the normal input price on
  Google, OpenAI and Anthropic. Batch processing is half price on all three.
- **Gemini free tier:** the Gemini Flash models have a free tier with daily request
  limits. During benchmarking, Gemini 3.8 Flash's limit was 20 requests per day
  **[measured]**. That suits development, not production traffic.
- **Model aliases:** from 1 December 2026, `gemini-2.5-flash` routes to
  `gemini-3.5-flash-lite`.

### Accuracy

No provider publishes a benchmark for this task: summarising a website into business,
SEO and audience insight. This document therefore makes no accuracy claims beyond
what was measured below, and does not claim any model is the most accurate.

## 3. Measured results

Run on 27 November 2026 with `scripts/benchmark_models.py`. Each site was fetched and
cleaned once, and the same content was sent to each model. Settings: reasoning effort
`low`, temperature 0.2, and a 16,000-character content limit.

The five sites cover an open-source project (python.org), an established SaaS product
(basecamp.com), a small SaaS (plausible.io), a local restaurant group
(pizzeriadelfina.com) and a local bakery (tartinebakery.com).

<!-- BENCHMARK_TABLE_START -->
| Model | Valid JSON | Valid first time | Median latency | Max latency | Avg tokens in / out | Avg cost |
|---|---|---|---|---|---|---|
| `gemini-3.5-flash-lite` | 5 / 5 | 5 / 5 | 7.3 s | 7.7 s | 2,481 / 2,732 | $0.0076 |
| `gemini-3.8-flash` | 0 / 5 | 0 / 5 | - | - | - | - |
<!-- BENCHMARK_TABLE_END -->

**Grounding checks for Gemini 3.5 Flash-Lite** (simple proxies, not a quality score):

- The brand name was found on the site in all 5 runs.
- Of the 25 services labelled `website_content`, **22 (88%)** were found in the
  site's own text. The other 3 were reasonable paraphrases, for example "Baking Books
  & Publications" for a bakery that sells its cookbooks.
- All SEO titles were 54 to 61 characters and all meta descriptions 137 to 152
  characters, without needing the repair step.

Reading the outputs (saved in the results file and in `docs/sample_response*.json`)
shows specific results. For python.org it named Node.js, Java and Rust as competitors
and gave download, documentation and job-board queries. For Tartine Bakery it named
Boudin Bakery, Arsicault and Model Bakery, and identified San Francisco, Los Angeles and
nationwide shipping as the geographic focus.

**Gemini 3.8 Flash:** every run failed. Google returned HTTP 503 ("model is currently
experiencing high demand"), and the backoff retries then used up the free tier's 20
requests per day for that model (HTTP 429). This is an **availability** result for the
free tier on this date, not a statement about output quality. It is also why the
service falls back to a different vendor.

**OpenAI models:** not run, because no OpenAI API key was available. Their latency and
quality are unmeasured; only their list prices are known.

## 4. Recommendation

| Item | Recommendation |
|---|---|
| Primary model | **Google `gemini-3.5-flash-lite`** |
| Fallback model | **OpenAI `gpt-6-luna`**, from a different vendor so one provider's capacity problems do not stop the service |
| Tokens per analysis | ~2,500 input and ~2,750 output [measured on Flash-Lite] |
| Cost per analysis | **$0.0076** on Flash-Lite [measured]; ~$0.0016 on GPT-6 Luna [estimated] |
| Response time | **7.3 s median** for the LLM step [measured], plus about 0.2 to 2 s to fetch the site [measured]; about 8 s end to end [measured on python.org and tartinebakery.com] |
| Upgrade path for harder sites | `gemini-3.8-flash` or `gpt-6.1-terra`, changed with one environment variable |

### Why this pairing

1. **Proven reliability.** Flash-Lite returned schema-valid JSON first time on 5 of 5
   real sites [measured], so the repair step was never needed.
2. **Grounding.** 88% of the services it attributed to a site appear in that site's
   text [measured], and every competitor was correctly labelled as AI-suggested.
3. **Cost and speed.** It costs under one cent per analysis [measured] and takes about
   7 seconds [measured].
4. **Resilience.** The benchmark showed that a single Gemini model can become
   unavailable (503 then 429). Falling back to a different vendor protects against
   exactly that.

### The trade-off to resolve

At list price, GPT-6 Luna and Claude Haiku 5.5 would cost about **a fifth** of Flash-Lite
per analysis **[estimated]**. They are unmeasured here, so their validity and quality
are unknown. Once an OpenAI key is available, the next step is:

```bash
python -m scripts.benchmark_models --models gemini:gemini-3.5-flash-lite openai:gpt-6-luna
```

If GPT-6 Luna matches Flash-Lite on first-try validity and grounding, swap the primary
and fallback in `.env`. That needs no code change.

**Not chosen:**

- **DeepSeek:** cheap, but its JSON mode does not enforce the schema, so more replies
  would need the repair step.
- **Groq:** very fast. Hosting only open-weight models makes it the weakest option for
  competitor knowledge.
- **Anthropic:** Claude Haiku 5.5 is a strong candidate at GPT-6 Luna's price. The
  `LLMProvider` interface in `app/services/llm_service.py` makes it a short class to add.

### Balancing accuracy, speed and cost

- Use the cheapest model that passes the benchmark as the primary.
- Keep reasoning effort at `low`. The task is mainly reading and summarising, and
  reasoning tokens are billed as output.
- Escalate to a larger model only when needed: when a site is unusually complex, or
  when the cheap model fails validation even after its repair attempt.
- For production, use a paid tier. Free-tier daily limits are small enough that a
  demo can exhaust them in an afternoon.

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
| Limit output, the bigger cost | Output tokens are most of the cost (section 1). List lengths are bounded in the schema, reasoning effort is `low` and `LLM_MAX_OUTPUT_TOKENS` caps the reply. |
| Provider discounts (next step) | Keep the system prompt and schema as a fixed prefix so automatic prompt caching can apply. Use batch APIs at half price for bulk, non-interactive analysis. |

## Sources

Checked 27 November 2026.

- Google: https://ai.google.dev/gemini-api/docs/pricing (now redirects to https://aistudio.google.com/docs/pricing), https://aistudio.google.com/docs/models, https://aistudio.google.com/docs/structured-output, https://aistudio.google.com/docs/rate-limits
- OpenAI: https://developers.openai.com/api/docs/pricing, https://developers.openai.com/api/docs/models, https://developers.openai.com/api/docs/models/gpt-6-luna, https://developers.openai.com/api/docs/guides/structured-outputs
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing, https://platform.claude.com/docs/en/about-claude/models/overview, https://platform.claude.com/docs/en/build-with-claude/structured-outputs
- DeepSeek: https://api-docs.deepseek.com/quick_start/pricing
- Groq: https://console.groq.com/docs/models, https://console.groq.com/docs/structured-outputs
