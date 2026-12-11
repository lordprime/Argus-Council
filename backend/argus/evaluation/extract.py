"""Per-seat performance records from a finished run's durable events (no model calls).

:func:`extract` is a pure function of the run's facts and its events, so it can be tested on a
hand-written event list and re-run on any stored run. Every rate is stored as a numerator and a
denominator in ``counts`` (never only as a ratio), so records of many runs add up exactly; the
ratios in ``scores`` are a convenience for this one run.

What each count means, and the paper it follows, is in docs/concepts/performance.md.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from argus.evaluation import stats
from argus.runtime.agent import classify_failure

# The count keys every record carries (all zero for a seat that did nothing), in a stable order.
COUNT_KEYS: tuple[str, ...] = (
    # participation and spend
    "thoughts",
    "tasks",
    "tasks_ok",
    "tasks_replayed",
    "task_fail_blocked",
    "task_fail_refusal",
    "task_fail_iteration_limit",
    "task_fail_other",
    "steps_assigned",
    "steps_done",
    "steps_failed",
    "steps_skipped",
    "tokens_in",
    "tokens_out",
    "reasoning_tokens",
    "cost_usd",
    "estimated_cost_usd",
    "latency_ms",
    "finish_length",
    "finish_error",
    # tools
    "tool_calls",
    "tool_ok",
    "tool_error",
    "tool_timeout",
    "tool_blocked",
    "tool_duration_ms",
    "tool_err_timeout",
    "tool_err_network",
    "tool_err_bad_arguments",
    "tool_err_not_found",
    "tool_err_blocked",
    "tool_err_other",
    # claims and citations
    "claims",
    "claims_with_evidence",
    "claims_with_confidence",
    "claims_upheld",
    "claims_rejected",
    "claims_revised",
    "claims_unresolved",
    "citations",
    "citations_checked",
    "citations_valid",
    "citations_fetched",
    "citations_fabricated",
    "citations_unchecked",
    # challenges
    "challenges_raised",
    "challenges_raised_settled",
    "challenges_raised_upheld",
    "challenges_received",
    "challenges_answered",
    "challenges_defended",
    "challenges_conceded",
    "challenges_unanswered",
    "defenses_unsupported",
    # calibration (stated confidence against the council's verdict)
    "calib_n",
    "calib_p_sum",
    "calib_y_sum",
    "brier_sum",
    "log_loss_sum",
    # positions
    "positions",
    "stance_comparisons",
    "stance_flips",
    "stance_flips_to_majority",
    # votes
    "votes_cast",
    "votes_abstained",
    "votes_counted",
    "votes_with_result",
    "votes_pivotal",
    # oversight and guardrails
    "intercepts_received",
    "thoughts_intercepted",
    "intercepts_loop",
    "intercepts_hold",
    "intercepts_block",
    "intercepts_issued",
    "corrections_received",
    "guardrail_violations",
    "approvals_requested",
    "approvals_rejected",
    "context_compactions",
    # providers and failure
    "provider_fallbacks",
    "provider_errors",
    "degraded_phases",
    "blamed",
)

CALIBRATION_PAIRS_KEPT = 100  # per seat per run; the sums above stay exact beyond it
TOOLS_KEPT = 30  # tool names listed per seat per run

# Final claim statuses (argus.runtime.council_bus and the converge phase of argus.runtime.debate) and
# what they say about the claim: 1 upheld, 0 rejected, None not settled.
CLAIM_OUTCOME: dict[str, int | None] = {
    "agreed": 1,
    "supported": 1,
    "rejected": 0,
    "conceded": 0,
    "contested": None,
    "disputed": None,
    "open": None,
    "revised": None,
}
YES_OPTIONS = frozenset({"approve", "sign"})

_SOURCE_N = re.compile(r"^\[?\s*source\s*#?\s*(\d+)\s*\]?$", re.I)
_CLAIM_ID = re.compile(r"^clm_\w+$")
_URL = re.compile(r"https?://[^\s\"'<>)\]]+", re.I)
_PROVIDER_ERROR = "provider error"


@dataclass
class Seat:
    member_id: str
    name: str = ""
    role: str = ""
    provider: str = ""
    model: str = ""
    overseer: bool = False
    ephemeral: bool = False
    stance: str | None = None


@dataclass
class RunFacts:
    """What the extractor needs to know about the run besides its events."""

    run_id: str
    mode: str
    status: str
    seats: list[Seat]
    depth: int = 0


@dataclass
class SeatRecord:
    seat: Seat
    counts: dict[str, float] = field(default_factory=lambda: dict.fromkeys(COUNT_KEYS, 0))
    models_used: Counter[str] = field(default_factory=Counter)
    tools: Counter[str] = field(default_factory=Counter)
    calibration: list[tuple[float, int]] = field(default_factory=list)

    def add(self, key: str, n: float = 1) -> None:
        self.counts[key] += n


@dataclass
class PairOutcome:
    kind: str
    source_key: str
    a_member_id: str
    b_member_id: str
    result: float  # 1: a won, 0: b won, 0.5: tie


@dataclass
class Extraction:
    records: list[SeatRecord]
    pairwise: list[PairOutcome]
    run: dict[str, Any]


def seats_from_snapshot(snapshot: dict[str, Any] | None) -> list[Seat]:
    """The run's seats as its council snapshot lists them (disabled seats left out)."""
    seats = []
    for m in (snapshot or {}).get("members") or []:
        if not isinstance(m, dict) or m.get("id") is None or m.get("enabled") is False:
            continue
        cfg = m.get("config") or {}
        seats.append(
            Seat(
                member_id=str(m["id"]),
                name=str(m.get("name") or ""),
                role=str(m.get("role") or ""),
                provider=str(m.get("provider") or "mock"),
                model=str(m.get("model") or "mock-1"),
                overseer=bool(cfg.get("overseer", False)) if isinstance(cfg, dict) else False,
            )
        )
    return seats


def normalise_url(url: str) -> str:
    """Scheme and host lower-cased, fragment and trailing slash dropped, ``www.`` ignored."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    host = (parts.hostname or "").lower().removeprefix("www.")
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/"), parts.query, ""))


def _ratio(num: float, den: float) -> float | None:
    return num / den if den else None


def scores_of(counts: dict[str, float]) -> dict[str, float | None]:
    """This run's ratios from its counts (``None`` where the denominator is 0)."""
    c = counts
    n = c.get("calib_n", 0)
    return {
        "task_success_rate": _ratio(c["tasks_ok"], c["tasks"]),
        "tool_success_rate": _ratio(c["tool_ok"], c["tool_calls"]),
        "citation_coverage": _ratio(c["claims_with_evidence"], c["claims"]),
        "citation_validity": _ratio(c["citations_valid"], c["citations_checked"]),
        "fabricated_citation_rate": _ratio(c["citations_fabricated"], c["citations_checked"]),
        "claim_upheld_rate": _ratio(c["claims_upheld"], c["claims_upheld"] + c["claims_rejected"]),
        "concession_rate": _ratio(c["challenges_conceded"], c["challenges_answered"]),
        "challenge_success_rate": _ratio(c["challenges_raised_upheld"], c["challenges_raised_settled"]),
        "stance_change_rate": _ratio(c["stance_flips"], c["stance_comparisons"]),
        "abstain_rate": _ratio(c["votes_abstained"], c["votes_cast"]),
        "vote_with_result_rate": _ratio(c["votes_with_result"], c["votes_counted"]),
        "brier": _ratio(c["brier_sum"], n),
        "log_loss": _ratio(c["log_loss_sum"], n),
        "overconfidence": (c["calib_p_sum"] - c["calib_y_sum"]) / n if n else None,
        "latency_ms_per_thought": _ratio(c["latency_ms"], c["thoughts"]),
        "cost_per_upheld_claim": _ratio(c["cost_usd"], c["claims_upheld"]),
    }


class _Extractor:
    def __init__(self, facts: RunFacts, events: list[dict[str, Any]]) -> None:
        self.facts = facts
        self.events = events
        self.records: dict[str, SeatRecord] = {s.member_id: SeatRecord(s) for s in facts.seats}
        self.pairwise: list[PairOutcome] = []
        self.run: dict[str, Any] = {"status": facts.status, "depth": facts.depth, "degraded_phases": []}

    def rec(self, member_id: Any, actor: dict[str, Any] | None = None) -> SeatRecord | None:
        if not member_id:
            return None
        mid = str(member_id)
        r = self.records.get(mid)
        if r is None:
            actor = actor or {}
            r = self.records[mid] = SeatRecord(
                Seat(mid, name=str(actor.get("name") or ""), role=str(actor.get("role") or ""))
            )
        return r

    # ------------------------------------------------------------ one pass over the events
    def run_all(self) -> Extraction:
        known_urls: set[str] = set()  # read by a tool: a citation was recorded for it
        seen_urls: set[str] = set()  # appeared in a tool's arguments or result preview
        source_numbers: set[int] = set()
        artifacts: set[str] = set()
        claims: dict[str, dict[str, Any]] = {}
        evidence: list[tuple[str, list[Any]]] = []  # (member_id, evidence items)
        challenges: dict[str, dict[str, Any]] = {}
        positions: list[dict[str, Any]] = []
        votes: dict[str, dict[str, Any]] = {}
        steps: dict[str, dict[str, Any]] = {}
        pending_tools: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)
        approvals: dict[str, str] = {}
        intercepted: set[tuple[str, str]] = set()
        chair: str | None = None
        plan_degraded = False
        last_failure: str | None = None
        halting: str | None = None

        for ev in self.events:
            t = ev.get("type")
            d = ev.get("data") or {}
            actor = ev.get("actor") or {}
            who = actor.get("member_id")
            if t == "member.joined":
                m = d.get("member") or {}
                if m.get("id"):
                    r = self.rec(m["id"], m)
                    assert r is not None
                    s = r.seat
                    s.provider, s.model = str(m.get("provider") or ""), str(m.get("model") or "")
                    s.role, s.name = s.role or str(m.get("role") or ""), s.name or str(m.get("name") or "")
                    s.ephemeral = bool(m.get("ephemeral", True))
            elif t == "council.role_assigned" and d.get("member_id"):
                r = self.rec(d["member_id"])
                if r is not None:
                    r.seat.stance = str(d.get("stance") or "") or None
            elif t == "thought.completed":
                r = self.rec(who, actor)
                if r is not None:
                    r.add("thoughts")
                    tokens = d.get("tokens") if isinstance(d.get("tokens"), dict) else {}
                    r.add("tokens_in", _num(d.get("tokens_in", tokens.get("in"))))
                    r.add("tokens_out", _num(d.get("tokens_out", tokens.get("out"))))
                    r.add("reasoning_tokens", _num(d.get("reasoning_tokens")))
                    r.add("cost_usd", _num(d.get("cost_usd")))
                    r.add("estimated_cost_usd", _num(d.get("estimated_cost_usd")))
                    r.add("latency_ms", _num(d.get("latency_ms")))
                    if d.get("finish") == "length":
                        r.add("finish_length")
                    elif d.get("finish") == "error":
                        r.add("finish_error")
                    if d.get("model"):
                        r.models_used[f"{d.get('provider') or r.seat.provider or '?'}/{d['model']}"] += 1
            elif t == "task.completed":
                r = self.rec(who or d.get("member_id"), actor)
                if r is not None:
                    r.add("tasks")
                    if d.get("replayed"):
                        r.add("tasks_replayed")
                    if d.get("ok"):
                        r.add("tasks_ok")
                    else:
                        reason = str(d.get("reason") or "")
                        key = f"task_fail_{reason}"
                        r.add(key if key in r.counts else "task_fail_other")
                        last_failure = r.seat.member_id
            elif t == "run.plan":
                chair = chair or who
                for s in d.get("steps") or []:
                    if isinstance(s, dict) and s.get("id"):
                        steps.setdefault(str(s["id"]), {})["assignee"] = s.get("assignee_member_id")
            elif t == "step.added":
                s = d.get("step") or {}
                if s.get("id"):
                    steps.setdefault(str(s["id"]), {})["assignee"] = s.get("assignee")
            elif t == "step.status":
                sid = str(d.get("step_id") or ev.get("step_id") or "")
                if sid:
                    st = steps.setdefault(sid, {})
                    st["status"], st["reason"] = d.get("status"), str(d.get("reason") or "")
                    st.setdefault("assignee", who)
                    if d.get("status") == "failed":
                        last_failure = st.get("assignee") or who
            elif t == "tool.call.started":
                r = self.rec(who, actor)
                if r is not None:
                    pending_tools[(r.seat.member_id, str(d.get("tool_call_id")))].append(d)
                    r.tools[str(d.get("tool") or "?")] += 1
                seen_urls.update(normalise_url(u) for u in _urls_in(d.get("args")))
            elif t == "tool.call.completed":
                r = self.rec(who, actor)
                if r is not None:
                    queue = pending_tools.get((r.seat.member_id, str(d.get("tool_call_id"))))
                    if queue:
                        queue.popleft()
                    status = str(d.get("status") or "ok")
                    r.add("tool_calls")
                    r.add(f"tool_{status}" if f"tool_{status}" in r.counts else "tool_error")
                    r.add("tool_duration_ms", _num(d.get("duration_ms")))
                    if status != "ok":
                        kind = classify_failure(status, str(d.get("result_preview") or "")) or "other"
                        r.add(f"tool_err_{kind}")
                seen_urls.update(normalise_url(u) for u in _URL.findall(str(d.get("result_preview") or "")))
            elif t == "citation.added":
                if d.get("url"):
                    known_urls.add(normalise_url(str(d["url"])))
                if isinstance(d.get("n"), int):
                    source_numbers.add(d["n"])
            elif t == "artifact.upserted" and d.get("path"):
                artifacts.add(str(d["path"]))
            elif t == "debate.claim" and d.get("claim_id"):
                cid = str(d["claim_id"])
                if cid in claims:
                    continue  # a claim recorded again (a resumed run) is still one claim
                author = d.get("author_id") or who
                claims[cid] = {
                    "author": author,
                    "status": d.get("status") or "open",
                    "confidence": d.get("confidence"),
                    "evidence": list(d.get("evidence") or []),
                }
                evidence.append((str(author), claims[cid]["evidence"]))
            elif t == "debate.claim_status" and d.get("claim_id") in claims:
                claims[d["claim_id"]]["status"] = d.get("status")
            elif t == "debate.challenge" and d.get("challenge_id"):
                challenges.setdefault(
                    str(d["challenge_id"]),
                    {
                        "challenger": d.get("challenger_id"),
                        "target": d.get("target_id"),
                        "state": "open",
                        "rejections": 0,
                        "answered": False,
                    },
                )
            elif t == "debate.response" and d.get("challenge_id") in challenges:
                ch = challenges[d["challenge_id"]]
                stance = d.get("stance")
                ch["answered"] = True
                if d.get("unsupported"):
                    ch["state"] = "unsupported"
                    r = self.rec(d.get("responder_id") or who)
                    if r is not None:
                        r.add("defenses_unsupported")
                else:
                    ch["state"] = {"defend": "answered", "concede": "conceded", "revise": "revised"}.get(
                        str(stance), ch["state"]
                    )
                evidence.append((str(d.get("responder_id") or who), list(d.get("evidence") or [])))
            elif t == "debate.resolution" and d.get("challenge_id") in challenges:
                ch = challenges[d["challenge_id"]]
                if d.get("outcome") == "accepted":
                    ch["state"] = "accepted"
                elif d.get("outcome") == "rejected":
                    ch["rejections"] += 1
                    ch["state"] = "open" if ch["rejections"] <= 1 else "rejected"
            elif t == "debate.position" and d.get("member_id"):
                positions.append(d)
            elif t == "vote.opened" and d.get("vote_id"):
                votes[str(d["vote_id"])] = {
                    "options": [o.get("id") for o in d.get("options") or [] if isinstance(o, dict)],
                    "quorum": d.get("quorum"),
                    "casts": [],
                    "result": None,
                }
            elif t == "vote.cast" and d.get("vote_id") in votes:
                votes[d["vote_id"]]["casts"].append(d)
                if _PROVIDER_ERROR in str(d.get("rationale") or "").lower():
                    r = self.rec(d.get("member_id") or who)
                    if r is not None:
                        r.add("provider_errors")
            elif t == "vote.closed" and d.get("vote_id") in votes:
                votes[d["vote_id"]]["result"] = d.get("result_option_id")
            elif t == "intercept.raised":
                target = d.get("target") or {}
                r = self.rec(target.get("member_id"))
                if r is not None:
                    r.add("intercepts_received")
                    tid = str(target.get("thought_id") or "")
                    if (r.seat.member_id, tid) not in intercepted:
                        intercepted.add((r.seat.member_id, tid))
                        r.add("thoughts_intercepted")
                    if d.get("reason") == "loop":
                        r.add("intercepts_loop")
                    if d.get("action") in ("hold", "block"):
                        r.add(f"intercepts_{d['action']}")
                issuer = self.rec(who, actor) if actor.get("kind") == "agent" else None
                if issuer is not None:
                    issuer.add("intercepts_issued")
            elif t == "correction.issued":
                r = self.rec(d.get("target_member_id"))
                if r is not None:
                    r.add("corrections_received")
            elif t == "guardrail.violation":
                target = d.get("target") or {}
                r = self.rec(target.get("member_id") or who, actor)
                if r is not None:
                    r.add("guardrail_violations")
                if d.get("action") == "halted":
                    halting = (r.seat.member_id if r is not None else None) or halting
            elif t == "approval.requested":
                r = self.rec(d.get("member_id") or who, actor)
                if r is not None and d.get("approval_id"):
                    r.add("approvals_requested")
                    approvals[str(d["approval_id"])] = r.seat.member_id
            elif t == "approval.resolved" and d.get("approval_id") in approvals:
                if d.get("decision") != "approved":
                    r = self.rec(approvals[d["approval_id"]])
                    if r is not None:
                        r.add("approvals_rejected")
            elif t in ("context.compacted", "context.condensed"):
                r = self.rec(d.get("member_id") or who, actor)
                if r is not None:
                    r.add("context_compactions")
            elif t == "provider.fallback":
                r = self.rec(d.get("member_id") or who, actor)
                if r is not None:
                    r.add("provider_fallbacks")
                    r.add("provider_errors")
            elif t == "phase.degraded":
                phase = str(d.get("phase") or "")
                self.run["degraded_phases"].append({"phase": phase, "error": str(d.get("error") or "")[:300]})
                # The plan is the chair's (it emits run.plan); other phases are not attributed.
                plan_degraded = plan_degraded or phase == "plan"

        if plan_degraded:
            r = self.rec(chair)
            if r is not None:
                r.add("degraded_phases")

        self._steps(steps)
        self._claims(claims)
        self._citations(evidence, known_urls, seen_urls, source_numbers, artifacts, claims)
        self._challenges(challenges)
        self._positions(positions)
        self._votes(votes)
        self._blame(halting, last_failure)
        return Extraction(list(self.records.values()), self.pairwise, self.run)

    # ------------------------------------------------------------ after the pass
    def _steps(self, steps: dict[str, dict[str, Any]]) -> None:
        for st in steps.values():
            r = self.rec(st.get("assignee"))
            if r is None or st.get("status") not in ("done", "failed", "skipped"):
                continue
            r.add("steps_assigned")
            r.add(f"steps_{st['status']}")
            if st["status"] == "failed" and st.get("reason", "").lower().startswith(_PROVIDER_ERROR):
                r.add("provider_errors")

    def _claims(self, claims: dict[str, dict[str, Any]]) -> None:
        """Claims, their evidence and their verdict; stated confidence against the verdict is a
        calibration pair (Brier 1950; log loss, Gneiting and Raftery 2007)."""
        for c in claims.values():
            r = self.rec(c["author"])
            if r is None:
                continue
            r.add("claims")
            if c["evidence"]:
                r.add("claims_with_evidence")
            status = str(c["status"] or "open")
            outcome = CLAIM_OUTCOME.get(status)
            if outcome == 1:
                r.add("claims_upheld")
            elif outcome == 0:
                r.add("claims_rejected")
            elif status == "revised":
                r.add("claims_revised")
            else:
                r.add("claims_unresolved")
            p = c["confidence"]
            if isinstance(p, int | float) and not isinstance(p, bool) and 0 <= p <= 1:
                r.add("claims_with_confidence")
                if outcome is not None:
                    pair = (float(p), outcome)
                    r.add("calib_n")
                    r.add("calib_p_sum", pair[0])
                    r.add("calib_y_sum", outcome)
                    r.add("brier_sum", stats.brier([pair]) or 0.0)
                    r.add("log_loss_sum", stats.log_loss([pair]) or 0.0)
                    if len(r.calibration) < CALIBRATION_PAIRS_KEPT:
                        r.calibration.append(pair)

    def _citations(
        self,
        evidence: list[tuple[str, list[Any]]],
        known_urls: set[str],
        seen_urls: set[str],
        numbers: set[int],
        artifacts: set[str],
        claims: dict[str, dict[str, Any]],
    ) -> None:
        """Each evidence item on a claim or an answer, checked against what the run actually read: a
        ``[Source n]`` or URL a tool recorded is valid and fetched, a URL that only appeared in a tool's
        arguments or results is valid, and a reference to nothing the run saw is fabricated. Other
        references (file names, free text) cannot be checked."""
        for member_id, items in evidence:
            r = self.rec(member_id)
            if r is None:
                continue
            for item in items:
                src = str((item.get("source") if isinstance(item, dict) else item) or "").strip()
                if not src:
                    continue
                r.add("citations")
                verdict = _check_source(src, known_urls, seen_urls, numbers, artifacts, claims)
                if verdict is None:
                    r.add("citations_unchecked")
                    continue
                r.add("citations_checked")
                if verdict == "fabricated":
                    r.add("citations_fabricated")
                else:
                    r.add("citations_valid")
                    if verdict == "fetched":
                        r.add("citations_fetched")

    def _challenges(self, challenges: dict[str, dict[str, Any]]) -> None:
        """Who won each settled challenge: the challenger when the target conceded, revised or had its
        answer rejected twice; the target when the challenger accepted its answer."""
        for chid, ch in challenges.items():
            a, b = self.rec(ch["challenger"]), self.rec(ch["target"])
            state = ch["state"]
            winner: float | None = None
            if state in ("conceded", "revised", "rejected"):
                winner = 1.0
            elif state == "accepted":
                winner = 0.0
            if a is not None:
                a.add("challenges_raised")
                if winner is not None:
                    a.add("challenges_raised_settled")
                    a.add("challenges_raised_upheld", winner)
            if b is not None:
                b.add("challenges_received")
                if ch["answered"]:
                    b.add("challenges_answered")
                if state == "accepted":
                    b.add("challenges_defended")
                elif state in ("conceded", "revised"):
                    b.add("challenges_conceded")
                elif state in ("open", "unsupported") and not ch["answered"]:
                    b.add("challenges_unanswered")
            if winner is not None and a is not None and b is not None and a is not b:
                self.pairwise.append(
                    PairOutcome("challenge", chid, a.seat.member_id, b.seat.member_id, winner)
                )

    def _positions(self, positions: list[dict[str, Any]]) -> None:
        """Stance changes between a seat's consecutive positions on the same claim, and whether a
        change moved to the other seats' majority of the round before (conformity: H. K. Choi et al.,
        "Debate or Vote: Which Yields Better Decisions in Multi-Agent Large Language Models?", 2025,
        arXiv:2508.17536; A. Wynn et al., "Talk Isn't Always Cheap: Understanding Failure Modes in
        Multi-Agent Debate", 2025, arXiv:2509.05396)."""
        by_round: dict[int, dict[str, dict[str, str]]] = defaultdict(dict)
        timeline: dict[str, list[tuple[int, dict[str, str]]]] = defaultdict(list)
        for p in positions:
            mid, rnd = str(p["member_id"]), _int(p.get("round"))
            stances = {
                str(s.get("claim_id")): str(s.get("stance"))
                for s in p.get("stances") or []
                if isinstance(s, dict) and s.get("claim_id")
            }
            by_round[rnd][mid] = stances
            timeline[mid].append((rnd, stances))
            r = self.rec(mid)
            if r is not None:
                r.add("positions")
        for mid, rounds in timeline.items():
            r = self.rec(mid)
            if r is None:
                continue
            rounds.sort(key=lambda x: x[0])
            for (prev_round, before), (_, after) in pairwise(rounds):
                for cid, stance in after.items():
                    if cid not in before:
                        continue
                    r.add("stance_comparisons")
                    if stance == before[cid]:
                        continue
                    r.add("stance_flips")
                    others = Counter(
                        s[cid] for o, s in by_round[prev_round].items() if o != mid and cid in s
                    ).most_common(2)
                    majority = (
                        others[0][0] if others and (len(others) == 1 or others[0][1] > others[1][1]) else None
                    )
                    if majority == stance:
                        r.add("stance_flips_to_majority")

    def _votes(self, votes: dict[str, dict[str, Any]]) -> None:
        """Ballots, abstentions, agreement with the result, and swing: whether changing this ballot
        alone would have changed the result (J. F. Banzhaf, "Weighted Voting Doesn't Work: A
        Mathematical Analysis", Rutgers Law Review 19, 1965)."""
        for v in votes.values():
            casts = v["casts"]
            result = v["result"]
            cosign = "sign" in v["options"]
            yes = sum(1 for c in casts if c.get("option_id") in YES_OPTIONS)
            no = sum(
                1 for c in casts if c.get("option_id") not in YES_OPTIONS and c.get("option_id") != "abstain"
            )
            for c in casts:
                r = self.rec(c.get("member_id"))
                if r is None:
                    continue
                option = c.get("option_id")
                r.add("votes_cast")
                if option == "abstain":
                    r.add("votes_abstained")
                    continue
                r.add("votes_counted")
                if result is None:
                    continue
                passed = result in YES_OPTIONS
                if (option in YES_OPTIONS) == passed:
                    r.add("votes_with_result")
                if _swing(option in YES_OPTIONS, passed, yes, no, cosign, v.get("quorum")):
                    r.add("votes_pivotal")

    def _blame(self, halting: str | None, last_failure: str | None) -> None:
        """A guess at the seat behind a failed or halted run: the seat a halting guardrail named, else
        the last seat whose task or step failed. Automatic blame is unreliable (S. Zhang et al.,
        "Which Agent Causes Task Failures and When?", 2025, arXiv:2505.00212)."""
        if self.facts.status not in ("failed", "halted"):
            return
        r = self.rec(halting or last_failure)
        if r is not None:
            r.add("blamed")


def _swing(voted_yes: bool, passed: bool, yes: int, no: int, cosign: bool, quorum: Any) -> bool:
    """Would the result change if this one ballot went the other way?

    A review vote passes when approvals are at least revisions. A co-signature passes with a quorum
    of signatures and no block or endorsed amendment; the amendments the council endorsed are not
    in the vote events, so a lone non-signature is taken as the one that stopped it.
    """
    if not cosign:
        y, n = (yes - 1, no + 1) if voted_yes else (yes + 1, no - 1)
        return (y >= n) != passed
    q = _int(quorum) or (yes + no) // 2 + 1
    if voted_yes:
        return passed and yes - 1 < q
    return not passed and no == 1 and yes + 1 >= q


def _check_source(
    src: str,
    known_urls: set[str],
    seen_urls: set[str],
    numbers: set[int],
    artifacts: set[str],
    claims: dict[str, dict[str, Any]],
) -> str | None:
    """``fetched``, ``valid``, ``fabricated``, or ``None`` when the reference cannot be checked."""
    m = _SOURCE_N.match(src)
    if m:
        return "fetched" if int(m.group(1)) in numbers else "fabricated"
    if _CLAIM_ID.match(src):
        return "valid" if src in claims else "fabricated"
    url = _URL.search(src)
    if url and url.start() == 0:
        u = normalise_url(url.group(0))
        if u in known_urls:
            return "fetched"
        return "valid" if u in seen_urls else "fabricated"
    if src in artifacts:
        return "valid"
    return None


def _urls_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return _URL.findall(value)
    if isinstance(value, dict):
        return [u for v in value.values() for u in _urls_in(v)]
    if isinstance(value, list):
        return [u for v in value for u in _urls_in(v)]
    return []


def _num(value: Any) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def extract(facts: RunFacts, events: list[dict[str, Any]]) -> Extraction:
    """Every seat's record and the run's pairwise outcomes. ``events`` are the run's durable events
    in ``seq`` order as ``{"type", "actor", "data"}``; for ``thought.completed`` the recorder passes
    only the scalars (``tokens_in`` and ``tokens_out`` in place of ``tokens``)."""
    return _Extractor(facts, events).run_all()
