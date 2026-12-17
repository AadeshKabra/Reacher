# How Reacher processes a query

The diagrams are Mermaid: GitHub renders them in Markdown, and they can be copied into any README as they are.
Purple boxes were added in December 2026 (E2 follow-up round, zero-lead retry, employer check).

## 1. Overview

```mermaid
flowchart TD
    A["You send a query<br/><i>POST /processQuery</i>"] --> B["Load your context<br/><i>login cookie, résumé profile, memory</i>"]
    B --> C["Route and plan<br/><i>LLM call: mode + 2-5 source tasks</i>"]
    C -->|GENERAL| G["Direct LLM reply"]
    C -->|PERSON or COMPANY| S["Search<br/><i>sources, checks, retries (section 2)</i>"]
    S --> X["Apply memory exclusions"]
    X --> R["Save chat and respond<br/><i>lead cards</i>"]
    G --> R

    classDef new fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class S new
```

## 2. Inside the search (`pipeline.search`)

```mermaid
flowchart TD
    P["Planner tasks"] --> CS["company_site<br/><i>team pages, blogs</i>"]
    P --> JB["job_board<br/><i>open roles</i>"]
    P --> OA["openalex<br/><i>researchers</i>"]
    P --> GH["github_org<br/><i>engineers</i>"]
    P --> WQ["web_query<br/><i>last resort</i>"]
    CS & JB & OA & GH & WQ --> AS{"Assess round 1<br/><i>enough people or pages?</i>"}
    AS -->|thin| R2["Round 2<br/><i>fallback rules, then LLM</i>"]
    AS -->|enough| SY["Synthesize<br/><i>LLM picks leads + quotes</i>"]
    R2 --> SY
    SY --> V["Verify<br/><i>name on a page we read</i>"]
    V --> E["Employer check<br/><i>works at the named company</i>"]
    E --> RC["Role check<br/><i>does the job asked for; never drops</i>"]
    RC --> RK["Rank<br/><i>role match first, conflicts last, then match tags vs résumé</i>"]
    RK --> PR["Profile links + best source<br/><i>LinkedIn/X the person published,<br/>own page over team page over OpenAlex</i>"]
    PR --> IM["Card images<br/><i>logo from the company's own site,<br/>photo from the person's own page</i>"]
    IM --> Z{"Zero leads left?"}
    Z -->|"yes, round 2 unused"| RT["One retry<br/><i>new tasks, synthesize again</i>"]
    Z -->|no| OUT["Answer"]
    RT --> OUT

    classDef new fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class AS,R2,E,RC,Z,RT,IM,PR new
```

All sources run in parallel, each within its own time budget. Blocked pages, robots.txt skips and errors are recorded, never worked around.

## 3. The follow-up round in detail (`followup.py`)

```mermaid
flowchart TD
    R1["Round 1 results"] --> A{"assess()<br/><i>code, no LLM</i>"}
    A -->|"≥ 6 people or ≥ 4 pages,<br/>and < half the tasks failed"| DONE["Synthesize round 1 only"]
    A -->|thin| F{"code_fallbacks()<br/><i>rule table</i>"}
    F -->|tasks found| RUN["Round 2: run ≤ 3 tasks"]
    F -->|nothing to try| L["llm_followup()<br/><i>sees kinds, errors, counts, hosts;<br/>never page text</i>"]
    L --> RUN
    RUN --> SYN["Synthesize pages from both rounds"]

    classDef new fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class A,F,L,RUN new
```

| When this fails | Fallback rule tries |
|---|---|
| `company_site` | `openalex` + `github_org` (people queries), `job_board` (company queries) |
| `github_org` | `company_site` |
| `openalex` | `company_site` |
| `job_board` | `company_site` (company queries only) |
| `web_query` | nothing |

Never the same source for the same company twice (names compared by letters and digits only), and never a source that was rate limited.

**Bounds:** at most one follow-up round per query (either trigger), at most 3 new tasks, no round 2 if round 1 took over 60 s, and any follow-up error keeps the first answer. `REACHER_FOLLOWUP=0` turns it off.

## 4. Employer check (`employer.py`)

```mermaid
flowchart TD
    V["Verified leads"] --> N{"Does the query name a company?<br/><i>planner targets found in the query</i>"}
    N -->|no| RK["Rank"]
    N -->|yes| EV{"Evidence for this lead?"}
    EV -->|"own site: page on the company's site"| KEEP["Keep"]
    EV -->|"record: GitHub / OpenAlex / JSON-LD lists the company"| KEEP
    EV -->|"wording: 'at X', 'joined X', 'X affiliation' near the name"| KEEP
    EV -->|none| DROP["Drop, count logged"]
    KEEP --> RK
    RK --> Z{"Zero leads left?"}
    Z -->|yes| RT["Zero-lead retry"]

    classDef new fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class N,EV,KEEP,DROP,Z,RT new
```

The LLM's own `company` field never counts as evidence. `REACHER_EMPLOYER_CHECK=0` turns it off.

## 4b. Role check (`role.py`)

```mermaid
flowchart TD
    Q["Router: role + role_terms<br/><i>'software engineer': SWE, software developer, ...</i>"] --> L["Each checked lead"]
    L --> T1{"Confirmed title has a role term?"}
    T1 -->|yes| M["match"]
    T1 -->|no| T2{"Confirmed title is another kind of job?<br/><i>source labels like OpenAlex 'Researcher' don't count</i>"}
    T2 -->|yes| C["conflict<br/><i>card says 'different role'</i>"]
    T2 -->|no| T3{"Role term right next to the name?"}
    T3 -->|yes| M
    T3 -->|no| T4{"Same kind of title, or the source implies it?<br/><i>GitHub → engineering, OpenAlex → research</i>"}
    T4 -->|yes| LK["likely"]
    T4 -->|no| U["unknown"]
    M & LK & U & C --> RK["Rank: match → likely → unknown → conflict,<br/>résumé score within each group. Nothing dropped."]

    classDef new fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class Q,T1,T2,T3,T4,M,C,LK,U,RK new
```

## 5. Synthesize vs rank

```mermaid
flowchart LR
    subgraph SY["Synthesize: LLM (planner.synthesize_results)"]
        direction TB
        S1["Reads: every page read<br/>(3,000 chars each), query,<br/>résumé, memory"] --> S2["Decides: who counts as a lead,<br/>using judgment"] --> S3["Outputs: name, title, company,<br/>source_url, evidence quote,<br/>relevance, summary"]
    end
    subgraph CK["Checks: code"]
        direction TB
        V["verify.py<br/>name, quote, email on the page"] --> E["employer.py<br/>works at the named company"]
    end
    subgraph RK["Rank: code (ranking.py)"]
        direction TB
        R1["Reads: 60 words around each<br/>name on its pages, résumé"] --> R2["Decides: order only,<br/>never drops a lead"] --> R3["Outputs: match_tags,<br/>match_score"]
    end
    SY --> CK --> RK
```

| | Synthesize | Rank |
|---|---|---|
| What runs it | An LLM call | Plain code |
| Job | Turn pages into a list of leads | Put the checked leads in the best order for you |
| Can add or remove people | Yes: it decides who is a lead | No: it only orders them |
| Uses judgment | Yes: role fit, relevance to the query | No: fixed weights (school 3, past company 2, role 2, location 1, skills/topics 1 each up to 3, evidence 0.5 each) |
| Can be wrong | Yes: names that aren't there, wrong employer, guessed titles. That's why verify and the employer check run after it | Only as good as the page text; every tag is on the page |
| Uses the other's output | — | The LLM's order is a tie-breaker worth at most 2 points |

## 6. Example: "Find ML engineers at Nvidia"

1. **Route and plan:** PERSON; tasks `company_site developer.nvidia.com`, `openalex NVIDIA`, `github_org NVIDIA`, `job_board Nvidia`, `web_query`.
2. **Round 1:** company site 11 items, OpenAlex 20 researchers, GitHub `RateLimited`, job board `NoBoardFound` (Nvidia uses Workday), web search `Blocked`.
3. **Assess:** 12 people, 18 pages, but 2 of 4 counted tasks failed → follow up.
4. **Round 2:** rules had nothing new; the LLM follow-up added one `company_site` crawl (8 items).
5. **Synthesize:** the LLM read both rounds' pages and listed people with source URLs and quotes.
6. **Verify:** 9 leads kept, 1 duplicate merged, 5 titles marked unconfirmed.
7. **Employer check:** query names Nvidia → 5 leads proven by Nvidia's own site, 4 by OpenAlex records, 0 dropped.
8. **Rank:** 6 of 9 got match tags against the résumé; sorted by score.
9. **Zero-lead retry:** skipped (9 leads). **Respond:** exclusions applied, chat saved, lead cards returned.

LLM calls per query: 2 to 4 (route and plan, maybe the follow-up planner, synthesize, maybe a second synthesis). Everything else is code with offline tests.
