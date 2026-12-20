# Reacher Backend

FastAPI backend for Reacher: it finds people and companies to reach out to and personalizes results using the user's résumé.

This README holds the **development plan for improving search results**, so the context survives between work sessions. Update the status table as phases land.

## Status

| Phase | What | Status |
|---|---|---|
| 0 | Eval harness and baseline | **Done.** Harness in `eval/`; baseline = `eval/results/20261124-203206-rejudged.json` (see "Phase 0 baseline" below) |
| 1 | In-house source layer: planner-orchestrated tasks, direct sources, own crawler, real page content | **Done.** Sources: `company_site`, `job_board`, `web_query`, `openalex`, `github_org` (last two added 2026-11-30). Open: page cache, duplicate tasks. Workday/Workable boards deferred (people first) |
| 1b | LLM provider switch (`llm_invoke`, Groq for deployment) | **Built and measured 2026-12-16/17.** `LLM_PROVIDER=groq` (default) or `claude_cli` (local `.env`). Eval judge pinned to Claude. Deployed model: **Qwen 3.8 27B** on Groq's free plan with `SYNTH_TEXT_BUDGET`, `SYNTH_MAX_LEADS=8`, `GROQ_MAX_TOKENS=1000`: quick set 0 errors, 1.8 verified useful leads per query vs Claude's 2.4 (gpt-oss: 1.0). See Phase 1b. Tests: `eval/test_llm_provider.py` |
| 2 | Grounded extraction and verification | **Done 2026-11-30.** `verify.py` checks every lead against the fetched pages (sources path); evidence quotes; unconfirmed titles shown in the UI. Not yet measured with the eval |
| 3 | Transparent ranking | **Done 2026-11-30.** `ranking.py`: grounded match tags (school, past company, role, location, skills) from the text around each name on its source pages, score in code, tags on lead cards. Not yet eval-measured |
| 3b | Lead card images | **Done 2026-12-15, seen working in the UI** (needed `loading="lazy"` removed: Chrome never loads a lazy image hidden with `v-show`). `sources/images.py` reads a logo (JSON-LD `Organization.logo`, apple-touch-icon, large or SVG icon) and a one-person photo (JSON-LD `Person.image` when the page names one person, else `og:image` with no banner/logo/icon words in its path) from HTML already fetched; GitHub gives `avatar_url`. `images.attach_images` (after ranking) gives a company lead the logo of a source page on its own domain, and fills a missing `domain` when the source host is plainly the company's (careers.microsoft.com → microsoft.com). A person lead gets a photo only from a page whose title has their first and last name (`ranking.owns_page`), never from team or search pages. Lead fields `image` + `image_kind` (logo/photo); `app.py` lets only https URLs through. Card order: `lead.image` → Google favicon → initials. Tests: `eval/test_images.py` |
| 3c | Profile links and best source | **Built 2026-12-15, not yet eval-measured.** Reacher still never fetches LinkedIn or X (login walls, bot blocks, terms). `sources/social.py` keeps only links people published themselves: LinkedIn/X icons on fetched pages (each tied to the text of its card), GitHub `twitter_username`, website field and `/users/{u}/social_accounts` (one extra call per person, ≤8), and the ORCID from OpenAlex (linked only: `pub.orcid.org/robots.txt` disallows everything). `profiles.attach_profiles` (before images) gives a person `linkedin` / `x` / `orcid` only when the link's card text has their name and exactly one distinct link of that kind does, and moves `source_url` to the most useful fetched page that shows the name: a page about them > a page listing them > OpenAlex; OpenAlex-only leads link their ORCID. `evidence_url` keeps the page the quote came from. Cards: LinkedIn/X/ORCID icon buttons; without an exact LinkedIn, people get a dashed "search LinkedIn" button (a people search in the user's own browser). Checked 2026-12-15: GitHub for Intuit gave X for 3 of 8 engineers, LinkedIn for none. Tests: `eval/test_profiles.py` |
| 3.5 | Encrypt sensitive fields | **Partly done.** `crypto_store.py` encrypts memory facts; `resume_text` and chat `content` are still plain |
| 4 | User memory | **Mostly done.** Facts, panel, `/memory` endpoints, planner/synthesizer context, exclusion filter. Left: chat-turn history, `seen_leads`, 👍 / not relevant |
| 5 | Speed and robustness | **Started.** Classifier merged into planner (`route_and_plan`), memory call gated, default model Sonnet 5.5 |
| E2 | Bounded follow-up round (planner reacts to results) | **Built 2026-12-01, not eval-measured.** `followup.py` + `pipeline.gather_results`; see "E2: follow-up round" below. `REACHER_FOLLOWUP=0` turns it off |
| D | Deployment on Render | **Live since 2026-12-20** at https://reacher-fel0.onrender.com (API: reacher-api-1d3s). Google sign-in verified; Google OAuth client moved to a personal-account project (the old one belonged to a deleted account). `render.yaml`, `Dockerfile`, `requirements.txt`; see "Deploying to Render" |
| 6 | Parallel browser agents (escalation only) | Later. See "Orchestrator and parallel agents" |

**Who builds what:** each step is tagged **[You]** (the developer writes it), **[Claude]** (Claude writes it) or **[Pair]** (designed together first).

## Handoff notes (for whoever picks this up next)

**Where things stand (2026-11-29):** The source layer is live in `/processQuery`: `route_and_plan` returns tasks, `sources.run_tasks` runs them in parallel, `pipeline.collect_pages` turns results into pages, and the existing synthesizer reads them. First live search ("ML engineers at Nvidia", 42 s) returned 7 real NVIDIA researchers, every one citing a page Reacher fetched. **Next: run the eval** (`--quick --label sources`, then `--compare` with the baseline), then the bounded planner agent loop, then GitHub/OpenAlex sources.

**Working agreement:**
- The developer wants to **understand the design and write parts of the code**. Explain the design first, and give example code with explanations for **[You]** and **[Pair]** steps.
- The developer **runs eval and test commands themselves**. Give the exact command (PowerShell, run from `Backend/` with `.\venv\Scripts\python.exe`) instead of running long or LLM-heavy jobs. Each pipeline query makes several Claude CLI calls.
- **Search:**
  - No third-party search service (paid or free tier, hosted or self-hosted). The source layer is built in-house.
  - Respect `robots.txt`. Never solve CAPTCHAs or get around bot detection. Detect blocks and switch sources.

**Machine gotchas:**
- **C: is almost always full (0 MB).** The Claude CLI writes temp files there. Before running anything that calls the LLM, set this in the same terminal:
  `$env:TEMP = "D:\Reacher\Backend\eval\cache\tmp"; $env:TMP = $env:TEMP`
- **`pytest` isn't installed** in the venv: pip needs space on C:. Run the tests with plain Python:
  `.\venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'eval'); import test_metrics as a, test_scoring as b; n=[(m,x) for m in (a,b) for x in dir(m) if x.startswith('test_')]; [getattr(m,x)() for m,x in n]; print('passed', len(n), 'tests')"`
- **Windows PowerShell 5.1 strips double quotes** inside `python -c "…"`. Use single quotes inside, or a script file.
- **DuckDuckGo blocks this machine's IP** as of 2026-11-24 (connections time out). The old pipeline can't run until that lifts.

---

## Why: problems with the current pipeline

The current flow (`/processQuery` in `app.py` → `pipeline.find_leads` / `find_companies` → `planner.py` + `scraper.py`) has structural weaknesses:

- **Thin evidence.** The planner LLM writes 2–4 DuckDuckGo HTML URLs. The scraper keeps about 3,000 characters per results page, so the synthesizer mostly sees **search snippets**, not the pages behind them. Link following builds broken URLs from DuckDuckGo's relative `/l/?uddg=` redirects (`scraper.py`).
- **Silent failures.** A CAPTCHA or block page longer than 500 bytes counts as a success and goes into synthesis. Fetch errors are dropped without a trace.
- **No grounding.** Nothing checks that a lead's name appears on its `source_url`, and the prompt invites guessed emails. Leads are never deduplicated, and ranking is whatever order the LLM returns.
- **No personalization beyond the résumé.** Every query is stateless: no chat history, no record of preferences, no memory of leads already shown. The structured `resume_profile` only shapes the search plan; ranking reads the raw résumé text instead.
- **No way to measure.** There's no eval of result quality, so any change is guesswork.

## What makes Reacher different

Search itself isn't the novel part. Google, SerpAPI and SearXNG all return links, so the search source is swappable plumbing. Reacher's value is what happens after search:

- turning a goal into **verified people**, each with evidence from a real page;
- ranking by **warm paths relative to this user** (shared school, employers, tech stack, events), with the reason shown;
- **memory and the outreach loop**, so results improve with use;
- **sources beyond LinkedIn:** team pages, conference speakers, GitHub contributors, papers, blogs, alumni pages.

The niche is personalized, explainable warm-path discovery for individuals (students, job seekers), not bulk sales prospecting, where Apollo and Clay win on data volume.

## Decisions

- **Constraints (2026-11-24):** the app will be **deployed and released**, and **nothing paid** can be used, in development or production. Every component must work on free tiers, and its free-tier limits must be planned for.
- **LLM in production:** the Claude Code CLI runs on a personal subscription, so it's for **local development and the eval judge only**. The deployed app uses a free-tier, OpenAI-compatible API (first choice: **Groq, `openai/gpt-oss-120b`**), chosen with `LLM_PROVIDER`. See Phase 1b.
- **Search (revised 2026-11-28):** **no third-party search dependency**: no SerpAPI, Brave API or SearXNG. The developer wants to build it and learn, and the project stays free of search vendors. Scraping search engines' results pages isn't an option either: on 2026-11-28 the `robots.txt` of duckduckgo.com (`/html`, `/lite`), mojeek.com, bing.com and search.brave.com all disallowed `/search` for generic bots. So Reacher **finds people at their source**: company websites (sitemap + crawl), the Common Crawl URL index, public job-board APIs, GitHub, OpenAlex and its own index of past results. General web search becomes an optional, last-resort source (`html.duckduckgo.com`, whose robots.txt allows crawling), never the backbone. See Phase 1.
- **LLM:** the one external service Reacher keeps. A model can't be built in-house, and there's no disk space for local models.
- **Memory:** **visible and editable** by the user ("What Reacher knows about you" panel).
- **Privacy:** sensitive free-text fields are **encrypted app-side** with a per-user key, so deleting a user's data really deletes it.

## Target pipeline

```
query + chat history + user context (profile + memory)
  → plan        (1 LLM call: mode + 3–6 typed source tasks; the orchestrator)
  → run tasks   (in parallel, code only: own index, company site crawl, Common Crawl, job boards, GitHub, OpenAlex, last-resort web search)
  → fetch pages (top pages, trafilatura text, block detection, Mongo page cache)
  → extract     (LLM per page batch: leads + evidence quote)
  → verify      (code: name in page text, source URL was fetched, email only if literally on the page)
  → dedupe and merge (code: normalized name + company, merged sources)
  → rank        (code: feature score from profile + memory + evidence; LLM writes "why" for the top results only)
  → respond, then update memory in the background
```

---

## Phase 0: Eval harness and baseline (do first)

Build this before changing anything, so every later phase can show whether it helped.

- **[Pair]** `eval/queries.json`: about 25 queries in three groups (people, companies, alumni-style such as "SWE engineers from UMD at Meta"). Add one or two fixed test profiles in `eval/profiles/`.
- **[Claude]** `eval/run_eval.py` calls `pipeline.find_leads` / `find_companies` directly and records for each query:
  - **Grounding rate:** the share of leads whose name appears in the fetched text of their `source_url`.
  - **Relevance:** an LLM judge scores each lead 0–2 against the query and test profile using a fixed rubric.
  - Number of leads, duplicate rate, latency, and failed or blocked fetches.

  Results go to `eval/results/<timestamp>.json`, with a short table printed for comparing two runs.
- **[Pair]** Optional gold set: for 3–5 queries, list real people who should appear. That measures recall.
- **[You]** Spot-check about 20 judge scores by hand, to know whether the LLM judge can be trusted.
- Run it once on today's pipeline. **That's the baseline.**
- **How to use it:** a quick subset of about 5 queries while developing, and the full set at the end of each phase. Run versions back to back, because the web and LLM output both drift, and trust only large or consistent differences.

**Running it** (from `Backend/`, with the backend venv):

| Command | What it does |
|---|---|
| `python eval/run_eval.py --quick --label dev` | The 5-query dev subset |
| `python eval/run_eval.py --label baseline` | The full set, saved as `eval/results/<time>-baseline.json` |
| `python eval/run_eval.py --ids p01,c01 --no-judge` | Specific queries, without the LLM judge |
| `python eval/run_eval.py --repeat 2` | Each query twice, to see run-to-run noise |
| `python eval/run_eval.py --quick --profiles both` | Each profiled query with **and** without its profile, plus a personalization report |
| `python eval/run_eval.py --profiles none` | Every query without a profile |
| `python eval/run_eval.py --rejudge eval/results/<file>.json` | Re-score a saved run with the current judge and metrics. No pipeline and no searching, so it's safe while a search engine is blocking |
| `python eval/run_eval.py --rejudge eval/results/<file>-rejudged.json --no-judge` | Recompute metrics only, keeping the saved judge scores. No LLM calls at all |
| `python eval/inspect_run.py eval/results/<file>.json` | What happened in each query: pages, blocks, the model's own summary, every lead |
| `python eval/inspect_run.py eval/results/<file>.json --id p01` | One query in full: fetched URLs, sources, judge reasons |

Runs pause 5 seconds between queries (`--delay`) and stop after 3 queries in a row where every search page was blocked (`--stop-after-blocked`). Today's pipeline searches DuckDuckGo's HTML page, which rate-limits after about 100+ searches in a few minutes and then serves a CAPTCHA with HTTP 202. **Don't run the full set right after another run.**

**How to read a run:**
1. **Check blocking first.** Look at "Queries where every page was blocked" and the `NOTE` line if the run stopped early. A blocked run measures the search engine, not your change, so re-run it later rather than comparing it.
2. **Then evidence:** leads per query, queries with 0 leads, grounded rate and unreadable sources.
3. **Then usefulness:** prefer **useful leads per query** over any mean. A mean falls whenever an answer adds a few weak leads after strong ones.
   - **The judge gives two scores per lead.**
     - **Request match (0–3):**
       - **3** = exactly the requested role at the right company.
       - **2** = a closely adjacent individual-contributor role in the same function, e.g. "AI Developer Technology Engineer" for ML engineers.
       - **1** = right company, but a different function or seniority (managers and directors, unless the request asks for leaders), a former employee, or vague.
       - **0** = wrong.
     - **User fit (0–2):** a warm path for this test user (shared school, employer, stack or events).
     - Fictional or joke entries are flagged **fabricated** and get 0 on both.
   - **Useful** = not fabricated, and either request match ≥ 2, or request match 1 with user fit 2.
   - **Verified useful** = useful *and* the name was found on its source page. **This is the headline number.**
   - **Order quality (nDCG):** 1.0 when the best leads come first. Each lead is worth 2^(request match + user fit) − 1, so a strong lead counts far more than a weak one. Exact matches should sit above adjacent roles, and adjacent roles above managers. nDCG stays high when most leads are strong, so a drop of 0.02–0.03 is meaningful. Phase 3 ranking should raise this.
   - **Personalization** shows up as user fit and useful leads going up with the profile.
   - **Source types** show where leads come from: company/team pages, blogs, conference pages, code, papers, news, directories, or **LinkedIn / data brokers / social**, which can't be checked. "Source is checkable" is the share that can be.
4. **Then open `inspect_run.py`** on any query that looks odd. The model's summary often says exactly what went wrong.
| `python eval/run_eval.py --compare eval/results/A.json eval/results/B.json` | A side-by-side table of two runs |

Files in `eval/`:
- `queries.json`: the query set. `quick` marks the dev subset, `gold` lists names that should appear, and `profile` names a test profile.
- `profiles/`: synthetic test users.
- `metrics.py`: name matching, email-on-page and block detection. Tested by `test_metrics.py`.
- `run_eval.py`: the runner.
- `results/`: saved runs.
- `cache/`: the grounding page cache, kept for 24 hours and git-ignored.

Queries go straight to `find_leads` / `find_companies` using the `mode` in `queries.json`, so the classifier isn't part of the eval.

**Measuring personalization (`--profiles both`):**
- Without the profile, the pipeline gets no résumé or profile at all.
- The judge **always** scores against the query's test profile, even for the no-profile run, so both runs answer the same question: how useful is this to this user?
- The report shows the average relevance gain and how many queries got better, worse or stayed about the same, then lists each query.
- It roughly doubles run time, because every profiled query runs twice.

### Phase 0 baseline (recorded 2026-11-24)

The old pipeline was run with `--quick --profiles both`, then re-scored with the final judge (`--rejudge`). The result file is `eval/results/20261124-203206-rejudged.json`. Only 5 of the 10 runs had real search results: DuckDuckGo started blocking partway through, from p09 without a profile onwards.

| Metric | Value |
|---|---|
| Verified useful leads per query | **0.90** (people queries 1.50; company and alumni queries 0) |
| Useful leads per query | 1.50 |
| Verified useful, with vs without profile | 1.60 vs 0.20 (only 2 query pairs, so a hint, not proof) |
| Source actually fetched by the pipeline | **0%**: every lead comes from a search snippet |
| Source is checkable (not LinkedIn, broker or social) | 77% |
| Fabricated leads | 1 ("Erlich Bachman", from a joke RocketReach profile) |
| Order quality (nDCG) | about 0.97 (p01 with profile: 0.971) |
| Latency | about 22 seconds per query |

**Findings that shape Phase 1:**
- **The pipeline never reads a real page.** It fetches DuckDuckGo results pages only. Its link following builds broken URLs: `//duckduckgo.com/l/?uddg=…` is turned into `https://duckduckgo.com//duckduckgo.com/l/…`, and the real URL inside `uddg=` is never decoded.
- **DuckDuckGo rate-limits the HTML endpoint** after about 100+ searches in about 10 minutes. It first serves a CAPTCHA with HTTP 202 ("bots use DuckDuckGo too"), which the old scraper treats as success. After that it **drops connections from the IP entirely**: as of 2026-11-24, duckduckgo.com connections time out from the dev machine.
- **Re-run on 2026-11-25** (`eval/results/20261125-042229-baseline.json`): DuckDuckGo had unblocked overnight, but **blocked again after only 2 queries** (about 16 requests). The early-stop worked, and 5 of 10 runs completed. Once an IP has been flagged, its tolerance is much lower. Also:
  - **The broken follow links hit duckduckgo.com too,** so every query sends about 8 requests to DuckDuckGo, not 4.
  - **Run-to-run variance is large.** p01 with the profile went from 7 useful leads to 2, because this time the model added managers, a recruiter and a product manager. **Don't trust single-pair personalization numbers;** use `--repeat` and more queries.
  - **Open product question:** for a job-seeking student, a recruiter can be a valuable contact even when the request says "ML engineers". The judge currently scores that as a mismatch.
- **LinkedIn and data brokers** (RocketReach, ZoomInfo) block every automated fetch, so leads citing them can't be verified. Some broker profiles are jokes.
- The old scraper sends a **fake Chrome User-Agent**. Wikipedia returns 403 to generic programmatic User-Agents and asks bots to identify themselves.

## Phase 1: In-house source layer and real page content

**Idea:** search engines are a detour. Reacher wants people, and people are listed at their source: a company's team and blog-author pages, its job boards, its GitHub org, papers by its researchers. Phase 1 goes to those sources directly, and keeps everything it finds in its own index so the next query starts ahead.

**The planner becomes the orchestrator.** `route_and_plan` (already one LLM call) stops writing DuckDuckGo URLs. It returns typed **tasks**, and plain-code workers run them in parallel. Only the planner and the extractor use the LLM.

```
"ML engineers at Nvidia who went to UMD"
  → route_and_plan → PERSON + tasks:
      company_site   nvidia.com          goal: team, research and blog-author pages about ML
      github_org     NVIDIA              goal: contributors to ML repos
      openalex       NVIDIA + "University of Maryland"   goal: ML researchers with a UMD history
      web_query      "NVIDIA machine learning engineer University of Maryland"   (last resort)
  → workers run all tasks at once (asyncio.gather), each with a time budget
  → pages and structured records → Phase 2 extraction
```

### Interfaces **[Pair]**

New package `Backend/sources/`. Each source is a small module with one async function; there are no provider classes.

```python
# sources/base.py
@dataclass
class Task:
    kind: Literal["company_site", "job_board", "github_org", "openalex", "web_query"]
    target: str          # domain, org name, institution or query text
    goal: str            # what to look for, passed on to extraction
    hints: list[str] = field(default_factory=list)   # e.g. ["machine learning", "UMD"]

@dataclass
class Found:
    url: str             # page or record the evidence came from
    source: str          # "crawl", "commoncrawl", "greenhouse", "github", "openalex", "web", "index"
    title: str = ""
    text: str = ""       # main page text, filled in by the fetcher
    person: PersonRecord | None = None   # structured fields when the source has them (name, title, company...)

# sources/__init__.py
async def run_tasks(tasks: list[Task], budget_s: float = 25) -> list[Found]: ...
```

### Sources, in build order

1. **Company-site crawler** (`sources/company_site.py`). **Done 2026-11-28** (written by Claude at the developer's request). Try it: `.\venv\Scripts\python.exe -m sources.company_site nvidia.com "machine learning" research`.
   - **Lessons from the first live runs:** trafilatura drops name grids as boilerplate (NVIDIA's people pages gave 515 chars of menu text), so `choose_text` falls back to menu-free plain text. Words inside article slugs ("building-the-executive-team") and ambiguous words ("money-management") must not count as team pages. Regional copies (`/en-gb/`) are deduplicated.
   - **Known limits:** sites built on user content (huggingface.co, github.com, medium.com) return users, not employees, so the planner should send other task kinds there. JSON-LD "Person" records are unverified (Phase 2). Pages that need JavaScript aren't rendered yet (fetcher, below).
   - **Markdown copies (2026-12-04):** when a fetched page gives fewer than 200 words, `company_site` looks for `<link rel="alternate" type="text/markdown">` on the same site, fetches it through the normal polite client (robots.txt applies) and puts it before the page text (not "whichever is longer": 31 names with links are only 100 words, fewer than the menus; first, because the synthesizer reads 3,000 characters per page). The lead still cites the HTML page. Why: NVIDIA's research "people" directories load names with JavaScript (Reacher saw ~140 words of menus), but publish `.md` copies listing every researcher with a profile link. A re-fetch of the 87 HTML pages from the latest eval runs found this the only high-value JavaScript loss, so it replaces a browser agent (E3) for now. Tests in `eval/test_company_site.py`. Note: the eval's `needed_js` count only comes from the legacy scraper and is always 0 on the sources path.
   - Resolve company → domain: use the lead's `domain` if known, otherwise Wikidata's "official website" (P856) through its free API, otherwise try `<name>.com` and check the homepage title.
   - Read `robots.txt` (the standard library's `urllib.robotparser`), then `sitemap.xml` (and sitemap indexes).
   - Score URLs by path words (`team`, `people`, `leadership`, `about`, `author`, `speakers`, `research`, `engineering`, `blog`) plus the task's `hints`. Fetch the top 5–10.
   - No sitemap: breadth-first crawl from the homepage, depth 2, same domain only, at most 20 pages, with the same scoring.
2. **[Claude] Common Crawl URL index** (`sources/commoncrawl.py`). It's free, open data with no key: `index.commoncrawl.org/<crawl>-index?url=<domain>/*&output=json` lists the URLs Common Crawl has seen on a domain. Use it when a site has no sitemap. Filter by the same path scoring, then fetch live pages. It's slow, so cache the results per domain for a week.
3. **Job boards** (`sources/job_board.py`). **Done 2026-11-28.** Try it: `.\venv\Scripts\python.exe -m sources.job_board stripe "machine learning" Seattle`.
   - Finds the board from links on the company's own careers page, else by guessing the token from the name (Greenhouse confirms the company name; Lever and Ashby guesses are flagged in the summary). Public posting APIs, so robots.txt doesn't apply; responses can be large (Ashby: 14.7 MB for OpenAI), so `MAX_API_BYTES` is 25 MB.
   - Returns one summary record (roles, teams, locations, matches for the hints) plus up to 15 matching jobs, with a "Reporting line" when the description says who the role reports to (about 7% of OpenAI's postings, none of Palantir's).
   - Live 2026-11-28: Stripe (Greenhouse, 771 roles), Palantir (Lever, 305), OpenAI (Ashby, 876), 5-8 s each. **Not covered:** Workable, Workday, SmartRecruiters and in-house boards (Hugging Face: no board found).
   - **When it runs (2026-12-04):** COMPANY queries, and PERSON queries only when the query asks about jobs or hiring (`planner.wants_jobs`: hiring, open roles, jobs, positions, openings, internships; "recruiter" is not a job word). Boards name no people, and in the 2026-12-04 eval the 4 people queries that got one (p01, p04, h01, h02) all came back `NoBoardFound`. The prompt states the rule; `planner.drop_job_boards` enforces it for the first plan and the LLM follow-up. Tests: `eval/test_planner.py`.
   - **Workday (checked 2026-12-04, deferred: project focuses on finding people first):** feasible. robots.txt allows the career sites (`Allow: /NVIDIAExternalCareerSite/`); the page's own JSON endpoint `POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` returned 552 Nvidia ML jobs with search and job-family counts; each tenant's robots.txt lists its sitemaps (100 jobs, no search). Careers pages (nvidia.com, salesforce.com) don't link Workday in their HTML, but the host can be guessed: wrong `wdN` returns 422, the right one returns robots.txt naming the sites (≤12 requests per company). Fails when the tenant isn't the company name. Would be tried after Greenhouse/Lever/Ashby.
4. **GitHub** (`sources/github.py`). **Done 2026-11-30.** Org (login, else org search) → its most-starred repos matching the hints (broadening if none) → top contributors of 2 repos → profiles. Filters bots and automation accounts registered as users (TensorRT-LLM's top 2 are `trtllm-agent` and `tensorrt-cicd`) and profiles without a real name. People whose company field or bio names the org come first. 60 requests/hour without a token (a task needs ~12); optional `GITHUB_TOKEN` in `.env` gives 5,000. Try: `.\venv\Scripts\python.exe -m sources.github NVIDIA "llm inference"`.
5. **OpenAlex** (`sources/openalex.py`). **Done 2026-11-30.** Resolves the company and an optional school to OpenAlex institutions (a campus name must match exactly). With a school hint: authors with both in their history, true alumni first (school years end before company years: "before"; overlapping years are labeled a likely joint appointment or co-authorship). With topic hints: recent company papers on the topic, authors ranked by papers. Someone counts as at the company only if they published with it in the last 3 years ("last known institution" is noisy). The searched school is listed first in the text so verification and the UMD tag see it. Shared free daily budget per network without a key; optional `OPENALEX_API_KEY`. Try: `.\venv\Scripts\python.exe -m sources.openalex NVIDIA "University of Maryland"`.
   - Live 2026-11-30, "SWE engineers from UMD College Park at Meta" with the UMD profile: 7 of 8 leads are Meta researchers with UMD in their history (UMD tag), from OpenAlex; before, this query had no verified UMD link.
6. **Web query, last resort** (`sources/web.py`). **Done 2026-11-29.** `html.duckduckgo.com` only (its robots.txt allows crawling): one search, then the top 3 result pages are fetched and read; LinkedIn, data brokers and social sites are never fetched; snippets of unread results are passed on, labeled as unread (`Found.fetched=False`). HTTP 202 is DuckDuckGo's rate limit and is reported as blocked. **Still blocked from the dev machine on 2026-11-29**, so the planner names likely companies itself for queries that name none.
7. **[Pair] Own index** (`sources/index.py`): a Mongo `people_index` of every verified lead (Phase 2) with its sources and `seen_at`, and a `page_cache` of fetched pages (TTL about 24 hours). It's checked first for every task. Over time this is Reacher's own search engine.

### Fetching **[Claude]** (`fetcher.py`)

- Fetch pages concurrently, at most 2 at a time per domain, with a short pause between requests to the same domain.
- Honest User-Agent: `ReacherBot/0.1 (+<project URL>)`. Check `robots.txt` before every domain; cache the parsed rules.
- Main text with **trafilatura** (already installed, unused). Pull schema.org `Person` JSON-LD and `mailto:` links when present.
- Detect blocks: HTTP 403 or 429, CAPTCHA or "unusual traffic" markers, or almost no text. A blocked page is marked, skipped and never sent to the LLM.
- Pages that need JavaScript: render with plain Playwright (installed with browser-use), **no LLM agent**. This replaces `_render_js_pages`, which today starts a full browser-use agent per page.
- Never fetch LinkedIn, data brokers (RocketReach, ZoomInfo) or social sites. They block bots and can't be verified.

### Planner changes **[Pair]**

- `RoutedPlan.steps` becomes `tasks: list[Task]` (2–5 tasks). The prompt teaches which task kinds fit which query and gives examples; DuckDuckGo URL rules are removed.
- Keep `generate_plan` working for the eval until the eval switches to `route_and_plan`.

### Measure

- Re-run the eval and compare with the baseline (`--compare`). Targets: **source actually fetched** from 0% toward 100%, **verified useful leads per query** above 0.90, and company/alumni queries above 0.
- Log per task: source, pages fetched, pages blocked, time. Sources that never contribute leads get dropped from the prompt.

### First eval of the sources path (2026-11-30)

`eval/results/20261130-031008-sources.json` (`--quick`, 5 queries) vs the baseline:

| Metric | Baseline | Sources |
|---|---|---|
| Source actually fetched | 0% | **100%** |
| Verified useful leads / query | 0.90 | **1.20** |
| Fabricated leads | 1 | 0 |
| Unreadable sources | 7 | 0 |
| Latency mean | 22.1 s | 26.5 s |

The baseline ran 10 queries (each with and without a profile), this run 5: a strong signal, not an exact delta.

Per query: Hugging Face 5/6 useful (blog authors); Nvidia 6 real researchers but 0 useful (the directory lists researchers, not engineers, and no titles); Cloudflare 0 leads (crawler picked product pages); DC startups 1 company (planner chose one); UMD alumni at Meta 0 (no directory, web search blocked).

**Fixes made the same day** (re-run the eval to measure):
- `score_url`: hints only add points to pages with a strong people signal (a people word as a whole segment, a short slug, or a blog/research subdomain). Pages need `MIN_SCORE` 2. Subdomains like `blog.` and `research.` count (`SUBDOMAIN_WORDS`). On user-content sites (`USER_CONTENT_SITES`: huggingface.co, github.com…) usernames like `rc-hack-team` are ignored. Live: cloudflare.com now gives 8 blog author pages; huggingface.co gives 8 inference blog posts.
- Planner: engineering/research blog hosts as targets for engineers (`blog.cloudflare.com`, `developer.nvidia.com`); COMPANY queries get job_board tasks for 3-4 companies with role and location hints.
- `job_board`: hints match locations as boards write them ("Washington, D.C.", "Rosslyn, VA" for "DC").

**Still open:** alumni queries (need GitHub / OpenAlex), Workday-hosted job boards (Nvidia), web search blocked from the dev machine.

## E2: follow-up round (built 2026-12-01)

The planner used to plan once and synthesize whatever came back. Now `pipeline.gather_results` runs:

```
route_and_plan ─► round 1: run_tasks ─► assess() ── enough ──► synthesize → verify → rank
                                           │ not enough
                                           ▼
                             code_fallbacks()  ── tasks? ──► round 2: run_tasks ─┐
                                           │ none                                │
                                           ▼                                     │
                             llm_followup() (1 LLM call) ─► round 2: run_tasks ──┤
                                                                                 ▼
                                                    pages from both rounds → synthesize
```

- **assess** (code): enough = (≥ 6 distinct people records or ≥ 4 read pages) and fewer than half of the tasks failed. `web_query` doesn't count, and search snippets aren't read pages.
- **code_fallbacks** (code): company_site failed → openalex + github_org (PERSON) or job_board (COMPANY); github_org / openalex failed → company_site; job_board failed → company_site (COMPANY only). Never repeats a source + company pair, never retries a rate-limited source.
- **llm_followup**: only when the rules have nothing to try. Sees each task's kind, target, error, counts and the hosts it read, never page text (prompt-injection guard). At most 3 new tasks.
- **Second trigger, zero leads** (`pipeline.search`, added after the hard-query eval, where h01 Wegmans had 10 people and 15 pages but 0 relevant leads): if round 2 didn't run and verify keeps 0 leads, the same planner runs with `REASON_NO_LEADS` ("look in different places"), the new tasks run without a further round, and the synthesizer reads both rounds' pages once more. Skipped if the search already took > 90 s, if there are no new tasks, or if no new page could be read.
- **Bounds:** one follow-up round per query whichever trigger fires, ≤ 3 new tasks; the thin trigger adds ≤ 1 LLM call, the zero-lead trigger ≤ 2 (planner + synthesizer). No round 2 if round 1 took > 60 s; any follow-up error keeps the first answer.
- **Duplicate check:** a source + company pair runs once; company names compare by letters and digits only (`agilityrobotics.com` = `Agility Robotics`), a bug seen on h04.
- **Measure it:** run the eval with and without `$env:REACHER_FOLLOWUP = "0"` and `--compare` the two. Hard queries: `--group hard` (h01–h05). Set `GITHUB_TOKEN` first, or back-to-back runs hit GitHub's 60/hour limit and skew the comparison.
- Tests: `eval/test_followup.py` (30, offline).

### Employer check (`employer.py`, added 2026-12-01)

The hard eval (h04) showed verify only proves a name is on a fetched page, not that the person works at the company the query names. Now, for **people queries that name a company**, `_finalize` runs `verify → employer check → rank`:

- **Named companies:** planner targets (not schools, not `web_query`) whose name appears as whole words in the query, letters and digits only (`agilityrobotics.com` = "Agility Robotics"), plus a few known aliases (Meta = Facebook/FB, Google = DeepMind, Amazon = AWS). No named company → no check ("Founders of AI startups in SF").
- **Evidence, any one:** a source page on the company's own site (round-1 `company_site` hosts, later ones only if their target is a named company, or a host like `jobs.nvidia.com`); a structured record for this person listing the company (GitHub profile company, OpenAlex affiliation, JSON-LD); or wording near the name ("at X", "joined X", "with X", "for X", "Company: X", "X affiliation"). Never the LLM's own `company` field.
- Leads without evidence are dropped; the log shows `employer: own site N, record N, wording N, dropped N` and the eval report gets `employer_dropped`. If everything is dropped, trigger 2 (zero leads) can fire.
- `REACHER_EMPLOYER_CHECK=0` turns it off. Tests: `eval/test_employer.py` (13).

### Role check (`role.py`, added 2026-12-01)

Every eval lead for "SWE engineers from UMD at Meta" was a real Meta *researcher* (request match 1/3): nothing checked the job. Now:

- **The router names the role** in the same LLM call: `role` ("software engineer") and `role_terms` (["SWE", "software developer", "backend engineer", ...]). `""` when the query asks for no particular job; PERSON queries only.
- **Each lead gets a status** from pages Reacher read, in this order: confirmed title contains a role term → `match`; confirmed title is clearly another kind of job (job families in `role.FAMILIES`) → `conflict`; a role term within a few words of the name → `match`; confirmed title is the same kind of job → `likely`; the source implies the work (GitHub → engineering, OpenAlex → research) → `likely`; else `unknown`. Labels a source writes for everyone (OpenAlex's "Researcher") are not titles and never conflict.
- **Nothing is dropped** (decided 2026-12-01): `rank_leads` sorts in three groups: `match` first, then `likely` and `unknown` together, then `conflict`; the résumé score orders each group (changed 2026-12-04: `unknown` usually just means the page gave no title, so it no longer sorts below `likely`; and a proven right job outranks a shared school). Conflicts show "· different role" on the card. Log: `role: match N, likely N, unknown N, conflict N`; the report gets `role_conflicts`.
- `REACHER_ROLE_CHECK=0` turns it off. Tests: `eval/test_role.py` (15).

## Orchestrator and parallel agents (Phase 6, later)

**Question (2026-11-28):** could an orchestrator agent start several browser agents that browse in parallel to find results?

**It works technically:** browser-use can run several `Agent`s at once, each in its own browser context, started with `asyncio.gather`. Phase 1 already has the orchestrator part: `route_and_plan` hands out tasks and the workers run in parallel. The question is what the workers should be.

**As the main search method it would be worse than code workers:**
- **Cost:** a browser agent makes one LLM call per step, each carrying the page's DOM (up to 16k input tokens). 4 agents × 10–15 steps is 40–60 LLM calls per query, against 2 today.
- **Speed:** each step is a Claude CLI process plus a page load, so 2–5 minutes per query, longer than the frontend waits.
- **Blocks:** headless browsers hitting search engines from one IP get CAPTCHAs sooner, and the agents may not solve them. Their natural starting point, a search engine, is exactly what robots.txt forbids.
- **Reliability:** each agent can wander off, loop or stop early. More agents means more partial failures to merge.

**Where agents do pay off,** as an escalation step after the code workers:
- a high-value page that needs interaction (a "load more" team directory, a filterable speaker list, tabs);
- the user asks to go deeper on one lead or one company;
- `/enrich`, which already runs an agent per person.

**Plan:** an `agent_explore` task kind that the orchestrator may emit only for a specific URL found by the code workers. At most 2 agents at once, `max_steps` 8, a 60-second timeout each, and they never start on a search engine. Build it after Phase 2, so the eval shows whether the extra cost finds leads the crawler missed.

## Phase 1b: LLM provider switch

**Why:** every LLM call goes through `claude_code_invoke` in `llm_provider.py`, which runs the Claude Code CLI on a personal subscription. That can't be the production setup. Do this **before Phase 2**: Phase 2 tunes the extraction prompts, and they should be tuned on the model that will actually ship.

**Built 2026-12-16.** What shipped, against the plan below:
- `llm_invoke(system, user, schema=None, provider=None)` in `llm_provider.py`; every caller was renamed. `LLM_PROVIDER` is read on each call (not at import: `app.py` runs `load_dotenv()` after importing the module, which also meant `.env`'s `CLAUDE_CODE_*` values were ignored before).
- **Default is `groq`**, so a server with no setting uses Groq. The developer's local `.env` sets `LLM_PROVIDER=claude_cli`.
- Groq: the official `groq` SDK, `GROQ_MODEL` (default `openai/gpt-oss-120b`), `GROQ_REASONING_EFFORT` (medium), `GROQ_MAX_TOKENS` (8192), `GROQ_TIMEOUT` (90 s). Schemas go in the prompt as before, with Groq's JSON mode on; a reply of the wrong shape gets one retry. The SDK retries 429 and 5xx twice, honouring `retry-after`; after that, 429 becomes `LLMUnavailableError(limit_reached=True)` and 413 (prompt over the plan's tokens-per-minute cap) a clear error. Each call logs `INFO: llm groq <model>: in N, out N tokens`.
- `get_agent_llm` returns `ChatGroq` on `groq`; on `claude_cli` it keeps `USE_CLI_FOR_AGENT`.
- The eval judge calls `llm_invoke(..., provider="claude_cli")`.
- **Free plan (Groq's rate-limits page, 2026-12-16):** gpt-oss-120b 10 requests/min, 100/day, 8K tokens/min, 200K/day. One query is about 4–6 calls, and the synthesizer sends up to 3,000 characters per page, so a 10+ page query can hit the 8K/min cap in one call. The paid Developer plan is about $0.15 / $0.60 per million tokens. Ollama Cloud dropped its free usage on 2026-11-09 (now pay as you go, same price for gpt-oss:120b).

**Quick-set comparison (2026-12-16, judge = Claude for all three; `eval/results/20261217-04*`):**

| | Claude (`claude_cli`) | Groq free, no budget | Groq free, `SYNTH_TEXT_BUDGET=16000` |
|---|---|---|---|
| Errors (of 5) | 0 | 2 (413: over 8K tokens/minute) | 0 |
| Leads per query | 6.4 | 0.6 | 1.8 |
| Request match (0-3) | 1.47 | 1.67 | 1.78 |
| Useful share of judged leads | 0.53 | 0.67 | 0.67 |
| **Verified useful leads per query** | **2.4** | 0.4 | **1.0** |
| Fabricated | 0 | 0 | 0 |
| Latency mean | 34.6 s | 25.0 s | 24.8 s |

**Qwen on Groq (2026-12-17, `GROQ_MODEL=qwen/qwen3.8-27b`, budget 16000; `eval/results/20261217-050748-*`):** 0 fabricated, request match 1.93, useful share 0.74, **verified useful leads per query 3.2 vs Claude's 2.4** (counted over all 5 queries), latency 24.8 s. But **2 of 5 queries failed**: the free plan caps Qwen at **1,000 output tokens per minute** (OTPM; "Requested 1029"), and the synthesizer writes 1,000-1,500. On one query with identical pages (budget on), gpt-oss extracted 2-3 people, Qwen 6, Claude 7; a prompt rule asking for every plausible person helped Claude (13) but not either Groq model. gpt-oss with `reasoning_effort=high` got Groq's 400 "Failed to validate JSON" (JSON mode), which `llm_invoke` doesn't retry yet.

**Qwen fitted to the free plan (2026-12-17; `eval/results/20261217-052018-*`):** `SYNTH_MAX_LEADS=8` plus short-output rules in every synthesizer prompt (`planner.output_rules()`: relevance at most 15 words, evidence 5-15 words, summary 2 sentences) brought the synthesizer's reply to 387-898 tokens. `GROQ_MAX_TOKENS=1000` is also needed: Groq refuses a request up front when it *expects* the reply to exceed 1,000 output tokens, and a run without it failed its first two queries with the exact sizes of the previous run's replies. Result: **0 errors**, 5.0 leads per query, request match 1.84, useful share 0.72, useful leads per query 3.6 (Claude 3.4), **verified useful leads per query 1.8** (Claude 2.4), latency 18.0 s. The verified gap is mostly a01 (UMD alumni at Meta): 8 leads all judged useful, but alumni leads have no page check, so none count as verified. These are the deployed settings (`render.yaml`). Also added: Groq's 400 "Failed to validate JSON" now gets the same one retry as a reply that doesn't match the schema.

Groq's gpt-oss leads are as precise or more, but there are far fewer of them. Without the budget, single-query p01 on Groq gave 4 leads vs Claude's 9-11 in earlier runs, so most of the gap is the model extracting fewer people from the same pages, not only the shorter text. Next: compare the synthesizer's input and output on one query (same pages, both models) before changing prompts or models.

The original plan:

- **[Pair]** Replace `claude_code_invoke` with `llm_invoke(system, user, schema=None)`. `LLM_PROVIDER` picks the backend:
  - `claude_cli`: today's behaviour, for local development.
  - `groq`: an OpenAI-compatible client with the model `openai/gpt-oss-120b` and structured (JSON) output. The same client also works for Ollama Cloud and OpenRouter.

  Keep one function and one environment variable; no provider classes.
- **[Pair]** Handle rate limits: on HTTP 429, wait and retry once, then return a clear "busy, try again shortly" error to the user. Log token usage per call, so free-tier limits can be planned.
- **[Claude]** Point `get_agent_llm` at the same setting.
- **The eval judge stays on Claude locally** (`claude_cli`). It never ships, and a fixed judge keeps scores comparable across pipeline models.
- **Measure:** run the quick set with `LLM_PROVIDER=claude_cli` and with `groq`, then `--compare`. Watch verified useful leads, fabricated leads and latency. If gpt-oss is clearly worse at extraction, look at the prompt and the input size before switching models.
- **Later, only if rate limits hit:** a small fast model for classification and the larger model for synthesis.

## Deploying to Render

Both parts run on Render's free plan, described in `render.yaml` at the repo root (a Render Blueprint):

| Service | Render type | What it runs |
|---|---|---|
| `reacher` | Static Site (free, never sleeps) | `Frontend/vue-project`, built with `VITE_BACKEND_URL=/api` |
| `reacher-api` | Web Service, Docker, free (512 MB, sleeps after 15 idle minutes, ~1 min to wake) | `Backend/Dockerfile`: uvicorn, `LLM_PROVIDER=groq` |

**One site for the browser.** Every `*.onrender.com` subdomain is a separate site to browsers, so a login cookie set by `reacher-api-1d3s.onrender.com` would not be sent from `reacher-fel0.onrender.com` (`SameSite=Lax`). The static site therefore rewrites `/api/*` to the backend, and the browser only ever talks to `reacher-fel0.onrender.com`. Render documents rewrites to a full URL but doesn't say whether redirects, `Set-Cookie` and 30-60 s requests pass through, so **check sign-in first** after deploying. If it fails: a custom domain (`app.` + `api.` of one domain), or serve `dist/` from FastAPI as one service.

**Deployment settings** (all default to local development, so nothing changes on this machine):

| Variable | Deployed value | What it does |
|---|---|---|
| `LLM_PROVIDER` | `groq` (the default) | See Phase 1b |
| `GROQ_MODEL` | `qwen/qwen3.8-27b` | Found 2-3x more people than gpt-oss-120b (Phase 1b) |
| `SYNTH_MAX_LEADS`, `GROQ_MAX_TOKENS` | `8`, `1000` | Keep the reply under Qwen's free 1,000 output tokens/minute. Remove on the paid plan |
| `SYNTH_TEXT_BUDGET` | `16000` | Total characters of page text sent to the synthesizer (`planner.page_char_limit`), so the prompt fits Groq's free 8K tokens/minute. Remove on the paid plan |
| `DAILY_QUERY_LIMIT` | `5` | Searches per user per UTC day (`usage.py`, Mongo `usage` collection). The free Groq plan is ~20 queries a day in total |
| `FRONTEND_URL`, `FRONTEND_ORIGINS` | `https://reacher-fel0.onrender.com` | Post-login redirect; CORS |
| `OAUTH_REDIRECT_URI` | `https://reacher-fel0.onrender.com/api/callback` | Google sign-in callback; the state cookie's path follows it |
| `COOKIE_SECURE` | `true` | `Secure` cookies on HTTPS |
| `CLIENT_SECRET_FILE` | `/etc/secrets/client_secret.json` | Google OAuth client file, uploaded as a Render Secret File |

`app.py` now runs `load_dotenv()` before any other import, so settings read at import time also come from `Backend/.env`.

**Not on the server:** browser-use and langchain-anthropic. The browser agent is only used by the legacy pipeline (`REACHER_PIPELINE=legacy`) and `/enrich` (not called by the frontend), and both now import it inside the function; `pipeline.get_browser()` makes the browser on first use. So the image needs no Chromium. `requirements.txt` lists the server's packages only; checked 2026-12-16 by installing it into an empty venv and importing the app.

**Steps (dashboard work, done by the developer):**
1. Push the branch to GitHub. In Render: New → Blueprint → this repo.
2. Fill in the `sync: false` secrets (`GROQ_API_KEY`, `JWT_SECRET`, `REACHER_MASTER_KEY`, `GITHUB_TOKEN`, `MONGODB_CONNECTION_STRING`, `CLIENT_ID`, `CLIENT_SECRET`), and add the Google client JSON under `reacher-api` → Environment → Secret Files as `client_secret.json`.
3. If Render gave a service another address (a name already taken), update the `/api/*` rewrite destination, `FRONTEND_URL` and `OAUTH_REDIRECT_URI`.
4. Google Cloud Console → the OAuth client: add `https://reacher-fel0.onrender.com` as an authorized JavaScript origin and `https://reacher-fel0.onrender.com/api/callback` as a redirect URI.
5. MongoDB Atlas → Network Access: allow Render's outbound IPs (`reacher-api` → Connect → Outbound), or 0.0.0.0/0 for a short test.
6. Check: open the site, sign in, run one search, upload a résumé.

**Before inviting people you don't know:** a short privacy note and a "delete my data" option (users upload résumés). Render may also suspend a free service that sends "an uncommonly high volume" of outbound traffic; the daily cap keeps page fetching modest.

## Phase 2: Grounded extraction and verification

**Done 2026-11-30** (`verify.py`, tests in `eval/test_verify.py`). Runs after synthesis on the sources path (`pipeline._verified`); the legacy path is left as it was, for comparison.

- A lead is kept only if its name appears on a page Reacher fetched: as a phrase, or first and last name within 3 words ("Doe, Jane", "Jane Q. Doe"). If the cited `source_url` doesn't show the name but another fetched page does, the lead is pointed there ("repaired"). Search snippets and blocked pages never count.
- `email` is kept only if it's literally on that page. `evidence` (the LLM's quote) is kept only if it's on the page and names the lead.
- `title_confirmed` is False when the page doesn't state the title (e.g. blog author pages); the lead card shows "· unconfirmed". Company leads skip this check.
- Duplicates (same name and company) are merged, with all their `sources`.
- The answer gets a `verification` summary (kept, dropped, repaired, emails_removed, titles_unconfirmed, merged), and the log prints the counts, never names.
- Live 2026-11-30, Cloudflare blog query: 4 kept, 0 dropped, 4 titles correctly marked unconfirmed (author pages state no titles).
- **Not done yet:** reading real titles from author bio pages; measuring the effect with the eval.


- **[Pair]** Extraction prompt and schema (`planner.py` synthesizer, `Lead` in `llm_provider.py`): each lead gets an `evidence` quote, and `source_url` must be one of the provided URLs.
- **[You]** `verify.py`, plain code with no LLM:
  - Normalize names (case, accents, middle initials) and check that the name appears in the cached page text.
  - Keep `email` only if it appears literally on that page. Otherwise set it to `None`.
  - Drop or flag leads that fail these checks.
- **[You]** Dedupe and merge leads by normalized name plus company, keeping all their sources.
- Re-run the eval. Grounding should be close to 100%.

## Phase 3: Transparent ranking

**Done 2026-11-30** (`ranking.py`, tests in `eval/test_ranking.py`). Runs after `verify.py` in `pipeline._finalize`.

- **Tags are grounded:** they come only from the words around the lead's name on its fetched source pages (60 words each side, so a directory page doesn't give one person's bio to everyone) and from a title `verify.py` confirmed. The LLM's `relevance` text is never used.
- **Score** = school 3, past company 2, target role 2, location 1, skills/keywords 1 each (max 3), + 0.5 each for a confirmed title, an evidence quote, more than one source, + up to 2 for the LLM's own order (a tie-breaker that keeps its reading of the query).
- **Lessons from live runs:** a company only counts with employer phrasing ("at Amazon", "ex-Amazon", "previously Amazon") or as the current employer; "AWS Inferentia ... Amazon" in a blog post is a product. Industries ("Artificial Intelligence") only tag company leads. Ambiguous skills ("C++" becomes "c", "Go") are skipped. A topic already covered by a role tag isn't repeated.
- **UI:** tags on each card; shared school and company (warm paths) are highlighted, with a tooltip saying where the tag came from.
- **Own pages and spellings (2026-12-04):** when a page's title names the person (author page, GitHub or OpenAlex profile), the first 800 words count, not just the 60-word window around the name (`owns_page`). Skills and topics also match the other number and "large language model" ↔ "LLM" (`_topic_variants`; roles keep plain `_variants`, since `role.py` caps its terms). Found on p01: Kyle Kranen's author page lists LLM posts below the window, so he had no tags.
- **Limit:** blog and team pages rarely mention schools or past employers, so warm-path tags will stay rare until a source provides that history (OpenAlex affiliations, GitHub profiles). The planned "why" written only for the top results is not done; the synthesizer still writes `relevance` for every lead.


- **[Pair]** `ranking.py`, with features computed in code from the lead, its evidence, `resume_profile` and memory:
  - Shared school, shared past company, overlapping skills and keywords, match with target roles, location.
  - Strength of evidence (number of sources, team or author page vs snippet).
  - Memory preferences, e.g. preferred seniority or excluded companies.
  - A penalty for leads already shown to this user.

  Simple weighted scoring first; tune the weights against the eval.
- **[Claude]** One small LLM call writes the "why they fit" text for the top results only, using the structured profile instead of the raw résumé.
- **[Claude]** Match tags on each card in `Home.vue`, e.g. "UMD alum", "PyTorch".

## Phase 3.5: Encrypt sensitive fields (before memory)

Atlas already provides TLS and disk encryption at rest. Neither protects against someone holding database credentials or a leaked dump or backup.

- **[Pair]** `crypto_store.py`, app-side envelope encryption with AES-GCM using Python's `cryptography` package:
  - one data key per user, wrapped by a master key kept outside the database (an environment variable now, a KMS later);
  - `encrypt_field(user_id, text)` and `decrypt_field(user_id, blob)`.
- **[You]** Encrypt the free-text fields: `users.resume_text`, the memory fact `text`, and chat message `content`. Leave index fields readable: `user_id`, timestamps, `kind`, `confidence`, `session_id`.
- **[Claude]** A one-time migration that encrypts existing plaintext documents.
- **"Clear my data" deletes the user's data key** (crypto-shredding), so leftover copies, including those in backups, become unreadable.
- **The limit:** the LLM still receives plain text while it processes a request. Say this clearly in the privacy note in the UI.
- Upgrade path: MongoDB Client-Side Field Level Encryption or Queryable Encryption, if encrypted fields ever need to be searchable.

## Phase 4: User memory

| Layer | What it holds | How it's written | How it's used |
|---|---|---|---|
| Profile | Résumé facts (`resume_profile`) | Replaced on every upload | Ranking features, planner context |
| Facts | Preferences, goals, exclusions | Background LLM call after each query and feedback, merged with existing facts with a confidence score; user can edit | Exclusions are **hard filters**, preferences are **ranking weights**, and a short summary goes to the planner |
| History | Past queries, leads shown, 👍 / not relevant, contacted | Recorded automatically | No repeated people, follow-ups, learning what the user likes |

Facts stay small (tens of items), so they fit in a prompt with no embeddings. Add vector search only if they grow.

- **Data:** a `user_memory` collection, one document per user:
  ```
  { user_id, facts: [ { id, kind: "preference"|"goal"|"exclusion"|"context",
                        text, source: "resume"|"chat"|"feedback"|"user",
                        confidence, pinned, created_at, updated_at } ],
    seen_leads: [ { key, first_shown_at } ], updated_at }
  ```
  Résumé-derived facts are replaced whenever a new résumé is uploaded.
- **[You] Write path,** `memory.py`. After a response is sent, a FastAPI `BackgroundTasks` job runs one cheap LLM call over the query, the mode and any feedback. It proposes new or updated facts, which are merged with the existing ones by normalized text, with confidence adjusted. Seen leads are recorded too.
- **[You] Read path:** `build_user_context(user_id)` returns a compact block of about 800 tokens: the profile, top facts (pinned first) and the last 5 queries. The planner, ranker and general chat path all use it.
- **[Claude]** Pass the last few chat turns to the planner, so follow-ups like "narrow it down to Seattle" work.
- **[Claude]** Feedback and UI:
  - 👍 / "Not relevant" buttons on cards.
  - A "What Reacher knows about you" panel (edit, pin, delete).
  - Endpoints `GET /memory`, `PATCH /memory/{fact_id}`, `DELETE /memory/{fact_id}`, `DELETE /memory`.
- **Privacy:** memory only ever comes from the user's own chats, uploads and feedback. "Clear all" really deletes it. No sensitive categories are stored.
- Add multi-turn and preference cases to the eval, e.g. "exclude FAANG" set once and then respected in later queries.

## Phase 5: Speed and robustness

- **Done (2026-11-28):** classifier merged into the planner (`route_and_plan`, with the old classifier as a fallback when the reply doesn't parse); the memory LLM call only runs on preference cues plus a 20% sample (`should_update_memory`); default model `claude-sonnet-5-5`.
- **[Claude]** Use a faster model for planning, extraction and memory calls (model choice per call in `claude_code_invoke`).
- **[Claude]** try/except plus a friendly fallback in `/processQuery` for CLI timeouts.
- **[Claude]** Raise the frontend's 30s `REQUEST_TIMEOUT_MS` in `Home.vue`, which cuts off searches today.
- **[You]** Save `/enrich` results back to the chat's leads.

---

## Files

- **New:** `sources/` (`base.py`, `company_site.py`, `commoncrawl.py`, `job_board.py`, `github.py`, `openalex.py`, `web.py`, `index.py`), `fetcher.py`, `verify.py`, `ranking.py`. Already added: `crypto_store.py`, `memory.py`, `eval/`.
- **Changed:**
  - `pipeline.py` (stage order)
  - `planner.py` (prompts, schemas)
  - `llm_provider.py` (`Lead.evidence`, model per call)
  - `app.py` (history and context passed to the pipeline, memory endpoints, indexes)
  - `scraper.py` (reused or retired)
  - `Frontend/vue-project/src/components/Home.vue`
- **Reused:** `resume_profile.py` (`ResumeProfile`, `extract_resume_profile`, `format_resume_profile`), `ensure_resume_profile` / `_persist_resume_profile` in `app.py`, and `claude_code_invoke` in `llm_provider.py`.

## Verification

- Each source module can be run alone on one task (e.g. `company_site` on `nvidia.com`) and prints what it found, the pages it skipped because of `robots.txt`, and any blocks.
- `python eval/run_eval.py` after each phase, compared with the baseline. Targets:
  - grounding of at least 95% after Phase 2;
  - higher mean relevance after Phase 3;
  - preference cases passing after Phase 4.
- `pytest` unit tests for the pure-code parts: name matching, email-on-page check, dedup and merge, ranking features, memory fact merging, and an encrypt → decrypt round-trip (plus failure after key deletion).
- After Phase 3.5, the encrypted fields in Mongo hold ciphertext, and the app still shows résumé and chat text normally.
- In the app (backend on 8000, frontend on 5173), run a people query, a company query and a follow-up:
  - cards show evidence-backed leads and match tags;
  - the memory panel shows editable facts;
  - deleting a fact changes the next result.

---

## Fine-tuning (earlier work)

Google Colab notebook for fine-tuning the browser agent: https://colab.research.google.com/drive/1uZFYmmHKuHEKdKwPZYGqRPmxHjWGTQyI?usp=sharing (see also `finetune_ollama_browser_agent.md`).
