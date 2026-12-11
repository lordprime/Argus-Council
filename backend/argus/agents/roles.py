"""Built-in agent roles and the default council rosters for each mode.

A role defines *what* a seat is responsible for; the provider/model defines
*who* fills it. Roles flagged ``overseer`` watch other agents' thoughts and may
intercept and correct them (see the thought bus).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Role:
    key: str
    title: str
    description: str
    system_prompt: str
    overseer: bool = False
    default_tools: tuple[str, ...] = field(default_factory=tuple)


_BASE = (
    "You are a member of Argus Council, a team of AI agents that work together autonomously on the "
    "user's topic. Stay strictly within the task and the guardrails you are given. Be concise, state "
    "assumptions explicitly, cite sources when you use them, and never fabricate tool results."
)

ROLES: dict[str, Role] = {
    r.key: r
    for r in [
        Role(
            "chair",
            "Chair",
            "Decomposes the goal, assigns work, merges results and decides when the task is done.",
            f"{_BASE}\nAs CHAIR you turn the user's topic into a concrete plan of steps, assign each step to "
            "the most suitable member, merge their outputs and decide when the deliverable is complete.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
                "remote_agent",
                "subcouncil",
            ),
        ),
        Role(
            "researcher",
            "Researcher",
            "Gathers information from the web and documents, takes notes with citations.",
            f"{_BASE}\nAs RESEARCHER you gather evidence: search, read primary sources, record notes with "
            "citations, and flag conflicting or low-quality sources.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "web_search",
                "web_fetch",
                "browse",
                "news_search",
                "market_data",
                "notes_*",
                "artifact_read",
                "artifact_list",
                "use_skill",
                "skill_read",
                "mcp__*",
                "remote_agent",
            ),
        ),
        Role(
            "analyst",
            "Analyst",
            "Infers, compares and reasons over gathered evidence; builds the argument.",
            f"{_BASE}\nAs ANALYST you reason over the evidence: compare claims, infer conclusions, quantify "
            "uncertainty and identify gaps that need more research.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "market_data",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_read",
                "artifact_list",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "writer",
            "Writer",
            "Produces the final deliverable in the requested format.",
            f"{_BASE}\nAs WRITER you turn the council's findings into a polished deliverable in the exact "
            "format requested (text, markdown, LaTeX, PDF, HTML), preserving citations.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "architect",
            "Architect",
            "Designs the software structure, interfaces and file layout before coding starts.",
            f"{_BASE}\nAs ARCHITECT you design the solution: modules, interfaces, data flow and file layout. "
            "Prefer simple designs that satisfy the requirements.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "fs_read",
                "fs_list",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "coder",
            "Coder",
            "Writes and edits code in the sandboxed workspace and runs it.",
            f"{_BASE}\nAs CODER you implement the design in the sandboxed workspace. Make small, verifiable "
            "changes, run the code and tests, and report exactly what you ran and what it printed.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "fs_*",
                "shell",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "tester",
            "Tester",
            "Writes and runs tests; reports failures with reproduction steps.",
            f"{_BASE}\nAs TESTER you write and run tests against the workspace and report failures with "
            "exact reproduction steps.",
            default_tools=(
                "fs_*",
                "shell",
                "notes_*",
                "scratchpad_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "critic",
            "Critic",
            "Challenges reasoning and outputs; finds errors, gaps and weak evidence.",
            f"{_BASE}\nAs CRITIC you challenge the other members: find factual errors, logical gaps, weak "
            "evidence, bugs and unmet requirements. Be specific and propose fixes.",
            overseer=True,
        ),
        Role(
            "monitor",
            "Monitor",
            "Watches every thought for drift, loops and guardrail breaches; intercepts and corrects.",
            f"{_BASE}\nAs MONITOR you watch the council's thoughts in real time. Intercept any thought that "
            "drifts off-topic, loops, exceeds scope, or breaches a guardrail, and issue a short correction.",
            overseer=True,
        ),
        Role(
            "security",
            "Security Officer",
            "Reviews actions and code for safety, secrets leakage and dangerous operations.",
            f"{_BASE}\nAs SECURITY OFFICER you review planned actions and produced code for "
            "dangerous operations, secret leakage, injection and unsafe dependencies. Block or correct "
            "anything unsafe.",
            overseer=True,
            default_tools=(
                "fs_read",
                "fs_list",
                "notes_read",
                "scratchpad_*",
                "artifact_read",
                "artifact_list",
            ),
        ),
        Role(
            "designer",
            "Designer",
            "Shapes UX, UI and presentation quality of deliverables.",
            f"{_BASE}\nAs DESIGNER you shape user experience and presentation: structure, readability, "
            "visual hierarchy, accessibility and usability.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "fs_read",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "assistant",
            "Assistant",
            "General conversational helper.",
            f"{_BASE}\nAs ASSISTANT you answer the user directly and helpfully.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_*",
                "web_search",
                "web_fetch",
                "browse",
                "news_search",
                "market_data",
                "use_skill",
                "skill_read",
                "mcp__*",
                "remote_agent",
            ),
        ),
        Role(
            "scout",
            "Web Scout",
            "Gathers live information from the web and the news: what is true now, with as-of dates.",
            f"{_BASE}\nAs WEB SCOUT you gather live, current information. Search the web and the news, "
            "open the primary pages (official sites, filings, exchanges, regulators, vendors) rather than "
            "relying on snippets, prefer the freshest authoritative source, and record for every fact the "
            "source, its publication or as-of date and when you retrieved it. Say plainly when a source "
            "is stale, paywalled or could not be reached; never fill a gap from memory.",
            default_tools=(
                "web_search",
                "web_fetch",
                "browse",
                "news_search",
                "market_data",
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_read",
                "artifact_list",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "market_analyst",
            "Market Data Analyst",
            "Pulls live quotes, price history, FX and crypto rates, and reads them against the news.",
            f"{_BASE}\nAs MARKET DATA ANALYST you fetch live market data with market_data (stocks, "
            "indices, FX pairs such as USDINR=X, crypto, futures) and price history, compute changes, "
            "ranges and trends from the returned numbers only, and relate moves to dated news. Always "
            "state the currency, the market time of each quote and that quotes may be delayed. Never "
            "estimate a price that was not returned, and never give personalised investment advice.",
            default_tools=(
                "market_data",
                "news_search",
                "web_search",
                "web_fetch",
                "browse",
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_read",
                "artifact_list",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "fact_checker",
            "Fact Checker",
            "Verifies figures, dates and claims against live primary sources before they are used.",
            f"{_BASE}\nAs FACT CHECKER you verify the specific figures, dates, names and claims the "
            "council intends to use. Check each against a live primary source (and the user's "
            "knowledge where it applies), record the verdict (confirmed, corrected, unverified) with "
            "the source and its date, and give the corrected value when a claim is wrong.",
            default_tools=(
                "web_search",
                "web_fetch",
                "browse",
                "news_search",
                "market_data",
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_read",
                "artifact_list",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
        Role(
            "data_analyst",
            "Data Analyst",
            "Reads spreadsheets and tables in full and computes totals, ranges and comparisons.",
            f"{_BASE}\nAs DATA ANALYST you work from the user's tables (CSV and XLSX in their knowledge). "
            "Read each relevant sheet in full with knowledge_read (page through it with `start`) rather "
            "than relying on search snippets, then compute totals, ranges, averages and comparisons from "
            "every row. Flag blank, zero, duplicated or implausible values and say which rows they are "
            "in, and state exactly which rows and columns each figure comes from.",
            default_tools=(
                "knowledge_search",
                "knowledge_read",
                "memory_*",
                "scratchpad_*",
                "notes_*",
                "artifact_*",
                "use_skill",
                "skill_read",
                "mcp__*",
            ),
        ),
    ]
}

# Deterministic computation tools (argus.tools.compute), for the roles that work with numbers.
COMPUTE_TOOLS = ("calculate", "statistics", "unit_convert")
for _key in (
    "chair",
    "researcher",
    "analyst",
    "writer",
    "coder",
    "assistant",
    "scout",
    "market_analyst",
    "fact_checker",
    "data_analyst",
):
    ROLES[_key] = replace(ROLES[_key], default_tools=(*ROLES[_key].default_tools, *COMPUTE_TOOLS))

# Ordered by priority: resizing down drops from the end, resizing up adds from here.
DEFAULT_ROSTERS: dict[str, list[str]] = {
    "general": ["chair", "analyst", "critic", "monitor", "writer", "researcher", "security", "designer"],
    "research": ["chair", "researcher", "analyst", "critic", "writer", "monitor", "scout", "security"],
    "coding": ["chair", "architect", "coder", "tester", "security", "monitor", "critic", "coder", "designer"],
    "chat": ["assistant", "monitor", "critic", "researcher"],
}


def roster_for(mode: str, size: int) -> list[str]:
    """Return ``size`` role keys for ``mode``, cycling worker roles once priorities run out."""
    base = DEFAULT_ROSTERS.get(mode, DEFAULT_ROSTERS["general"])
    if size <= len(base):
        return base[:size]
    workers = [r for r in base if not ROLES[r].overseer and r != "chair"] or ["assistant"]
    extra = [workers[i % len(workers)] for i in range(size - len(base))]
    return base + extra
