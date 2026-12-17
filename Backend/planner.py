import json
import os
import re
from llm_provider import llm_invoke, PlanResponse, RoutedPlan, SynthesisResponse
from resume_profile import format_resume_profile
from role import RoleQuery, parse_role
from sources import Task, parse_tasks

PLANNER_PROMPT = """You are a research planner for FINDING PEOPLE for cold outreach.
Given a user query and an optional structured user profile, output a JSON plan with search URLs to scrape.

RULES:
- Your goal is to FIND PEOPLE with names, job titles and contact information.
- Use DuckDuckGo for search (NOT Google — it blocks bots)
- Search format: https://duckduckgo.com/html/?q=YOUR+QUERY
- Replace spaces with + in the query.
- Do NOT link to generic career/about pages - these don't have individual people
- Do NOT include LinkedIn URLs (they block scraping)
- Output 2-4 URLs maximum
- The user query is the primary intent — never ignore it in favor of the profile
- When a profile is provided, combine query intent with profile skills, companies, schools, locations, and target roles
- Prefer warm-path angles when they fit the query (alumni + company, shared stack + team pages, industry speakers)
- Follow USER MEMORY: never search for anything it excludes; use its preferences and goals to shape searches.
  Items marked (guess) are hints only.
- Use RECENT QUERIES only to understand follow-ups (e.g. "narrow it down to Seattle"); otherwise plan for the current query.

GOOD SEARCH STRATEGIES for finding people:
- "site:nvidia.com ML engineer team" — finds team pages
- "nvidia machine learning engineer name email" — finds profiles
- "nvidia ML engineer speaker conference" — finds people who gave talks
- "nvidia machine learning blog author" — finds people who write
- "UMD alumni Stripe engineer" — alumni / warm-path style searches when school fits

Respond with ONLY valid JSON, no markdown:
{{
  "steps": [
    {{"url": "https://...", "goal": "what to extract from this page"}}
  ]
}}

User query: {query}

USER PROFILE (structured):
{profile}

{memory}"""

def parse_json(text: str):
  """Parse LLM JSON output, tolerating JSON fences"""
  cleaned = text.strip()
  if cleaned.startswith("```"):
    cleaned = cleaned.split("\n", 1)[-1]
  if cleaned.endswith("```"):
    cleaned = cleaned.rsplit("```", 1)[0]
  return json.loads(cleaned.strip())


async def generate_plan(query, prompt=None, profile=None, memory="No memory yet"):
  prompt = prompt or PLANNER_PROMPT
  result = await llm_invoke(
      system="You are a research planner. Respond with only valid JSON.",
      user=prompt.format(
          query=query,
          profile=format_resume_profile(profile),
          memory=memory or "No memory yet",
      ),
      schema=PlanResponse,
  )
  return [{"url": s.url, "goal": s.goal} for s in result.steps]


ROUTE_AND_PLAN_PROMPT = """You are the router and research planner for Reacher, an app that finds PEOPLE and COMPANIES for job-search cold outreach.

STEP 1. Classify the user query into exactly one mode:
- PERSON: find specific people, professionals or employees
- COMPANY: discover companies, startups or organizations
- GENERAL: anything else (advice, factual question, greeting, cold-email help)

STEP 2. If the mode is GENERAL, return "tasks": []. Otherwise plan 2-5 TASKS. Each task sends
one of Reacher's own source tools to look in one place. Plain code runs the tasks, so be specific.

TASK KINDS:
- company_site: crawls a company's own website for team, leadership, research, speaker and
  blog-author pages. target = the company's domain if you know it ("nvidia.com"), else its name.
  Best source of real names. Use it for every company the query names.
- job_board: reads the company's public job board (Greenhouse, Lever or Ashby): open roles,
  teams, locations. It names NO people. target = company name ("Stripe").
  Use it for COMPANY queries, and for PERSON queries only when the query itself asks about
  hiring, open roles or jobs ("engineers on teams that are hiring at Stripe").
- openalex: searches OpenAlex, the open database of research papers, for RESEARCHERS who published
  with the company, with their affiliation history by year. target = company or university name
  ("NVIDIA"). hints = research topics ("LLM inference") or ONE school ("University of Maryland").
  With a school hint it finds alumni: people whose history has the school, then the company.
  Best source for researchers and for alumni / warm-path queries.
- github_org: reads the company's GitHub org: top contributors to its repos matching the hints, with
  their profiles (company, location, bio). target = the GitHub org login ("NVIDIA", "huggingface",
  "facebookresearch", "cloudflare"). hints = technical topics ("llm inference", "pytorch").
  Best source for ENGINEERS who build things.
- web_query: one general web search, as a LAST RESORT. target = plain search words (no URLs,
  no "site:linkedin.com"). Often unavailable, so never rely on it alone. At most 1 per plan.

RULES:
- The user query is the primary intent — never ignore it in favor of the profile.
- PERSON queries:
  - Give each named company a company_site task. No job_board unless the query asks about hiring,
    open roles or jobs: it finds no people.
  - ENGINEERS (software, ML, infra): add a github_org task with the role's technology as hints.
  - RESEARCHERS or scientists: add an openalex task with the research topic as hints.
  - ALUMNI or a shared school (the query or the profile names a school, e.g. "from UMD"): add an
    openalex task with that school as the only hint. It is the only source that knows schools.
  - Stay within 5 tasks: drop web_query first when you need room.
  - Engineering and research blogs are the best place to find ENGINEERS by name: their posts name
    the authors. If the company has one on its own host, add a company_site task for that host as
    target, e.g. "blog.cloudflare.com", "engineering.fb.com", "developer.nvidia.com",
    "netflixtechblog.com". Always do this when the query mentions a blog.
  - A company's main site often lists only leaders or researchers. When the query asks for
    engineers, prefer the engineering blog host over the main domain.
  - If the query names NO company, choose 2-3 specific real companies that fit the query, the
    profile and the memory, and plan tasks for them. Add one web_query for the query itself.
- COMPANY queries:
  - Choose 3-4 specific real companies that fit the query, the profile and the memory (industry,
    location, stage, skills), and give EACH one a job_board task. Their open roles are the evidence
    of who is hiring, for what and where. Put the role and location in hints (e.g. ["security", "Washington"]).
  - Add a company_site task only when the query asks about the people or the culture.
  - Add one web_query for the query itself.
- hints: 1-4 short words or phrases the source should look for: roles, topics, teams, locations,
  schools (e.g. ["machine learning", "research", "Seattle"]). No full sentences.
- goal: one short sentence on what this task should find.
- Follow USER MEMORY: never plan a task for anything it excludes; use its preferences and goals.
  Items marked (guess) are hints only.
- Use RECENT QUERIES only to understand follow-ups (e.g. "narrow it down to Seattle"); otherwise plan for the current query.
- Prefer warm paths from the profile when they fit (shared school, past employers, tech stack): put them in hints.

STEP 3. PERSON queries only: name the ROLE the query asks for, so Reacher can check each person's job.
- role: the job, in a few plain words ("software engineer", "machine learning engineer", "recruiter",
  "engineering manager", "security engineer", "founder"). "" if the query asks for no particular job
  ("people at Stripe", "UMD alumni at Google"), and always "" for COMPANY and GENERAL.
- role_terms: 3-8 short phrases a team page, blog byline or profile would use for that job, most
  specific first, including common abbreviations and closely related titles
  (software engineer -> ["software engineer", "SWE", "software developer", "backend engineer",
  "frontend engineer", "full stack engineer"]). Not single generic words like "engineer" or "manager".

EXAMPLE
Query: "ML engineers at Nvidia who went to UMD"
{{"mode": "PERSON", "role": "machine learning engineer",
  "role_terms": ["machine learning engineer", "ML engineer", "deep learning engineer", "applied scientist", "AI engineer"],
  "tasks": [
  {{"kind": "openalex", "target": "NVIDIA", "goal": "UMD alumni now publishing at NVIDIA", "hints": ["University of Maryland"]}},
  {{"kind": "github_org", "target": "NVIDIA", "goal": "engineers on NVIDIA's ML repos", "hints": ["machine learning"]}},
  {{"kind": "company_site", "target": "developer.nvidia.com", "goal": "engineering blog authors on ML", "hints": ["machine learning"]}},
  {{"kind": "web_query", "target": "Nvidia machine learning engineer University of Maryland", "goal": "UMD alumni at Nvidia", "hints": []}}
]}}

Respond with ONLY valid JSON, no markdown:
{{
  "mode": "PERSON" | "COMPANY" | "GENERAL",
  "role": "..." or "",
  "role_terms": ["..."],
  "tasks": [
    {{"kind": "company_site" | "job_board" | "openalex" | "github_org" | "web_query", "target": "...", "goal": "...", "hints": ["..."]}}
  ]
}}

User query: {query}

USER PROFILE (structured):
{profile}

{memory}"""


# Words that mean the user asked about jobs or hiring. "recruiter" is not one: recruiters are people.
_JOB_WORDS = re.compile(
    r"\b(hiring|hires?|open (?:roles?|positions?)|openings?|jobs?|positions?|postings?|vacanc(?:y|ies)|internships?)\b",
    re.I,
)


def wants_jobs(query: str) -> bool:
    """True when the query itself asks about jobs, roles that are open, or who is hiring."""
    return bool(_JOB_WORDS.search(query or ""))


def drop_job_boards(tasks: list[Task], mode: str, query: str) -> list[Task]:
    """PERSON queries get no job_board task unless the query asks about jobs.

    Job boards name no people, so for "ML engineers at Nvidia" the task only cost 5-10 s and a
    task slot (p01, p04, h01, h02 in the 2026-12-04 eval: all NoBoardFound, 0 people). The prompt
    says so too; this enforces it when the LLM adds one anyway. COMPANY queries keep theirs."""
    if mode != "PERSON" or wants_jobs(query):
        return tasks
    kept = [t for t in tasks if t.kind != "job_board"]
    if len(kept) < len(tasks):
        print(f"INFO: planner: dropped {len(tasks) - len(kept)} job_board task(s), "
              f"the query doesn't ask about jobs")
    return kept


async def route_and_plan(query, profile=None, memory="No memory yet") -> tuple[str, list[Task], RoleQuery | None]:
  """One LLM call that classifies the query and, for PERSON/COMPANY, plans source tasks.

  Replaces the separate classifier call. Returns (mode, tasks, role); tasks is [] for GENERAL,
  role is None unless a PERSON query asks for a particular job (role.py checks leads against it).
  Invalid tasks are dropped one by one (sources.parse_tasks).
  """
  result = await llm_invoke(
      system="You are a query router and research planner. Respond with only valid JSON.",
      user=ROUTE_AND_PLAN_PROMPT.format(
          query=query,
          profile=format_resume_profile(profile),
          memory=memory or "No memory yet",
      ),
      schema=RoutedPlan,
  )
  tasks = [] if result.mode == "GENERAL" else drop_job_boards(parse_tasks(result.tasks), result.mode, query)
  role = parse_role(result.role, result.role_terms) if result.mode == "PERSON" else None
  return result.mode, tasks, role


SYNTHESIZER_PROMPT = """
You are a people-finding assistant that personalizes results based on the user's background.
TASK: From the scraped data below, extract specific people with their details.

USER' RESUME:
{resume}

For each person found, include:
- Full name
- Job title / role
- Company
- Any contact info (email, social profile URLs)
- Source URL where you found them

IMPORTANT:
- Only include REAL people you found in the data — do NOT make up names
- If the data doesn't contain specific people, say "No specific individuals found"
  and suggest better search strategies
- Do NOT recommend visiting LinkedIn or career pages — that's not actionable
{evidence_rules}

User Query: {query}

Scraped Data: {scraped_data}

{memory}

Present results clearly with names, titles, companies, and any contact info found. 
If you found relevant links that might have more info, mention them. 

PRIORITAZATION:
- Rank people who share the user's skills, industry, or interests higher
- Highlight shared backgrounds (same school, similar tech stack, overlapping experience)
- Flag potential "warm paths" - alumni connections, shared technologies, common interests
{memory_rules}

Respond with ONLY valid JSON, no markdown:
{{
  "leads":[
    {{
      "name": "Full Name",
      "title": "Job Title",
      "company": "Company Name",
      "email": "email if found, otherwise null",
      "source_url": "where_you_found_them",
      "relevance": "Why this person is a good fit based on the user's background and the query",
      "evidence": "a short exact quote from that page showing the name"
    }}
  ],
  "suggestions": "A brief summary of what relevant was found"
}}
"""


EVIDENCE_RULES = """- source_url: copy it exactly from one of the "--- From: <url> ---" lines above. Never a URL
  you remember or build yourself. Pages titled "snippets only" were never read: don't cite them.
- evidence: copy 5-15 words EXACTLY as they appear on that page, including the name. Don't paraphrase.
  verify.py checks it against the page; a lead whose name isn't on its page is dropped.
- title: the job title as written on the page. If the page states none, describe the role briefly
  (e.g. "Blog author, application security"); Reacher marks such titles as unconfirmed."""


SYNTH_MEMORY_RULES = """- Follow USER MEMORY: never include, recommend, or name in the summary anything it excludes.
- Rank results that match its preferences and goals higher. Items marked (guess) are hints only:
  they may nudge the order but must never remove a result.
- Ignore RECENT QUERIES here; they are only for planning."""


PAGE_CHARS = 3000        # text per page sent to the synthesizer
MIN_PAGE_CHARS = 500     # a budget never cuts a page below this


def page_char_limit(n_pages: int) -> int:
  """Characters of each page's text the synthesizer sees.

  SYNTH_TEXT_BUDGET caps the total across pages (0 or unset = no cap, each page gets PAGE_CHARS).
  Groq's free plan allows 8K tokens a minute, and the synthesizer is the biggest call, so a
  deployment on that plan shares a fixed budget among the pages instead of failing on big queries.
  """
  try:
    total = int(os.getenv("SYNTH_TEXT_BUDGET", "0") or 0)
  except ValueError:
    total = 0
  if total <= 0 or n_pages <= 0:
    return PAGE_CHARS
  return max(MIN_PAGE_CHARS, min(PAGE_CHARS, total // n_pages))


def output_rules() -> str:
  """Keeps the synthesizer's JSON short, appended to both synthesizer prompts.

  Groq's free plan caps Qwen at 1,000 output tokens a minute, and a long lead list ran over it
  (2 of 5 quick-set queries, 2026-12-17). SYNTH_MAX_LEADS (unset or 0 = no cap) limits the list;
  the length rules apply always.
  """
  try:
    max_leads = int(os.getenv("SYNTH_MAX_LEADS", "0") or 0)
  except ValueError:
    max_leads = 0
  lines = [
    "",
    "OUTPUT LENGTH (keep the JSON short):",
    "- relevance: one sentence, at most 15 words.",
    "- evidence: 5-15 words, copied exactly.",
    "- suggestions / summary: at most 2 sentences.",
  ]
  if max_leads > 0:
    lines.append(f"- At most {max_leads} leads: the ones that best fit the query.")
  return "\n".join(lines)


async def synthesize_results(query, scraped_pages: list, resume_text="", prompt=None, memory=""):
  prompt = prompt or SYNTHESIZER_PROMPT
  scraped_text = ""
  limit = page_char_limit(sum(1 for page in scraped_pages if page.success))
  for page in scraped_pages:
      if page.success:
          scraped_text += f"\n--- From: {page.url} ---\n"
          scraped_text += f"Title: {page.title}\n"
          scraped_text += page.text[:limit] + "\n"

  result = await llm_invoke(
      system="You are a people-finding assistant. Respond with only valid JSON.",
      user=prompt.format(
          query=query,
          scraped_data=scraped_text,
          resume=resume_text if resume_text else "No resume provided",
          memory=memory or "No memory yet",
          memory_rules=SYNTH_MEMORY_RULES if memory and memory != "No memory yet" else "",
          evidence_rules=EVIDENCE_RULES,
      ) + output_rules(),
      schema=SynthesisResponse,
  )
  return json.dumps(result.model_dump())



COMPANY_PLANNER_PROMPT = """You are a research planner for DISCOVERING COMPANIES.
Given a user query and an optional structured user profile, output a JSON plan with search URLs to scrape.

RULES:
- Your goal is to FIND COMPANIES, startups or organizations matching the query.
- Use DuckDuckGo for search (NOT Google — it blocks bots)
- Search format: https://duckduckgo.com/html/?q=YOUR+QUERY
- Replace spaces with + in the query.
- Prefer lists and directories: "top cybersecurity startups DC", "site:builtin.com", "site:ycombinator.com/companies", "site:wellfound.com"
- Do NOT include LinkedIn URLs (they block scraping)
- Output 2-4 URLs maximum
- The user query is the primary intent — never ignore it in favor of the profile
- When a profile is provided, bias searches toward companies that fit the user's skills, industries, locations, and target roles while still answering the query
- Follow USER MEMORY: never search for anything it excludes; use its preferences and goals to shape searches.
  Items marked (guess) are hints only.
- Use RECENT QUERIES only to understand follow-ups (e.g. "narrow it down to Seattle"); otherwise plan for the current query.

Respond with ONLY valid JSON, no markdown:
{{
  "steps": [
    {{"url": "https://...", "goal": "what to extract from this page"}}
  ]
}}

User query: {query}

USER PROFILE (structured):
{profile}

{memory}"""


COMPANY_SYNTHESIZER_PROMPT = """
You are a company-discovery assistant that personalizes results based on the user's background.
TASK: From the scraped data below, extract specific companies matching the query.

USER'S RESUME:
{resume}

IMPORTANT:
- Only include REAL companies found in the data — do NOT make up companies
- If nothing relevant was found, return an empty list and suggest better searches in "summary"
- Rank companies that fit the user's skills and interests higher
- source_url: copy it exactly from one of the "--- From: <url> ---" lines above. Never a URL
  you remember or build yourself. Pages titled "snippets only" were never read: don't cite them.
- evidence: copy 5-25 words EXACTLY as they appear on that page, including the company name.
{memory_rules}

User Query: {query}

Scraped Data: {scraped_data}

{memory}

Respond with ONLY valid JSON, no markdown:
{{
  "leads": [
    {{
      "name": "Company Name",
      "title": "One-line description of what they do",
      "company": "Location or stage if known, otherwise empty string",
      "email": null,
      "source_url": "company website or where you found it",
      "relevance": "Why this company fits the user's background and the query",
      "domain": "the company's own website domain, like nvidia.com, or null if unsure",
      "evidence": "a short exact quote from that page showing the company name"
    }}
  ],
  "summary": "A brief summary of what was found"
}}
"""