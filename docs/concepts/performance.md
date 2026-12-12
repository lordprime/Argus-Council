# Performance Records

Every run that finishes, whatever its status, leaves a performance record for each seat of its
council: what the seat did, what it cost, how its claims held up and how it voted. Records come
from the run's stored events alone. Making them calls no model, so they cost nothing and can be
recomputed at any time. The `/api/v1/performance` endpoints add records up over a window, rank
models and roles, and compare recent runs with earlier ones.

Records measure how a seat did **inside the council**, not whether the council was right. Read
[Caveats](#caveats) before you use them to choose a model.

## How records are made

When a run ends, the run manager reads the run's events, extracts one record per seat and stores
it in `agent_performance`. Pairwise outcomes (one seat's challenge against another's claim) go in
`performance_outcomes`. Two rules keep the numbers sound:

- **Counts, not ratios.** Every rate is stored as its numerator and denominator in `counts`, so
  records of many runs add up exactly. A group's rate is `sum(k) / sum(n)`, never an average of
  per-run ratios. The ratios in `scores` describe the one run only.
- **Idempotent and versioned.** Each row carries `metrics_version`. Recording a run again deletes
  its rows of that version and writes them again in one transaction, so a run never has two
  records for one seat. `POST /performance/runs/{id}/recompute` does this for a finished run, for
  example after the metrics change.

Recording never fails a run. If it fails, the run still finishes, the error is logged, and a
`performance.record_failed` event is added to the run.

Disabled seats get no record. Helpers that join during the run get one from their
`member.joined` event.

## Metrics

### Participation and spend

| Count | Source event |
| --- | --- |
| `thoughts`, `tokens_in`, `tokens_out`, `reasoning_tokens`, `cost_usd`, `estimated_cost_usd`, `latency_ms` | `thought.completed` |
| `finish_length`, `finish_error` | turns cut off at the token limit, or ended by an error |
| `tasks`, `tasks_ok`, `task_fail_blocked`, `task_fail_refusal`, `task_fail_iteration_limit`, `task_fail_other`, `tasks_replayed` | `task.completed` |
| `steps_assigned`, `steps_done`, `steps_failed`, `steps_skipped` | plan steps (`run.plan`, `step.added`) and their final `step.status` |

Derived: task success rate `tasks_ok / tasks`, model latency per turn `latency_ms / thoughts`,
cost per upheld claim `cost_usd / claims_upheld`.

### Tools

`tool_calls`, `tool_ok`, `tool_error`, `tool_timeout`, `tool_blocked` and `tool_duration_ms` come
from `tool.call.completed`. A failed call is also sorted into `tool_err_timeout`,
`tool_err_network`, `tool_err_bad_arguments`, `tool_err_not_found`, `tool_err_blocked` or
`tool_err_other`, by the same classifier the runtime uses to decide on retries. The record's
context lists the tools the seat called most (up to 30).

### Claims and citations

A claim is a `debate.claim`. Its verdict is its last `debate.claim_status`:

| Status | Counted as |
| --- | --- |
| `agreed`, `supported` | upheld |
| `rejected`, `conceded` | rejected |
| `revised` | revised (neither) |
| `open`, `disputed`, `contested` | unresolved |

**Citation coverage** is `claims_with_evidence / claims`.

Each evidence item on a claim or on an answer to a challenge is checked against what the run
actually read:

| Reference | Verdict |
| --- | --- |
| `[Source n]` that `cite` recorded, or a URL a tool fetched and recorded as a citation | valid, fetched |
| a URL that appeared in a tool's arguments or result preview | valid |
| a `clm_` id of a claim in the run, or a file the run wrote | valid |
| a `[Source n]`, claim id or URL that the run never saw | **fabricated** |
| anything else (free text, a file name not in the run) | unchecked |

URLs are compared after lower-casing the scheme and host and dropping `www.`, the fragment and
any trailing slash. **Citation validity** is `citations_valid / citations_checked`; the
**fabricated-citation rate** is `citations_fabricated / citations_checked`. Unchecked references
are kept out of both.

This checks that a source was seen, not that it says what the claim says. See
[Not measured yet](#not-measured-yet).

### Challenges

From `debate.challenge`, `debate.response` and `debate.resolution`. A challenge is settled for the
challenger when the target concedes or revises, or when the challenger rejects the answer twice.
It is settled for the target when the challenger accepts the answer.

| Count | Meaning |
| --- | --- |
| `challenges_raised`, `challenges_raised_settled`, `challenges_raised_upheld` | the seat's own challenges, and how many landed |
| `challenges_received`, `challenges_answered`, `challenges_defended`, `challenges_conceded`, `challenges_unanswered` | challenges against the seat |
| `defenses_unsupported` | answers the runtime marked as unsupported |

Derived: challenge success rate `challenges_raised_upheld / challenges_raised_settled`,
concession rate `challenges_conceded / challenges_answered`. A high concession rate is not good
or bad by itself: conceding a wrong claim is the right move.

Each settled challenge is also a **pairwise outcome**: challenger against target, `1` when the
challenger won and `0` when the target did. The leaderboard is built from these.

### Calibration

A claim with a stated confidence `p` and an upheld (`y = 1`) or rejected (`y = 0`) verdict is a
calibration pair. Each record stores the sums `calib_n`, `calib_p_sum`, `calib_y_sum`,
`brier_sum` and `log_loss_sum`, which stay exact, and keeps up to 100 pairs in its context for
binned measures.

| Measure | Formula | Source |
| --- | --- | --- |
| Brier score | `mean((p - y)^2)`; 0 is perfect, always saying 0.5 scores 0.25 | Brier, *Verification of forecasts expressed in terms of probability*, Monthly Weather Review, 1950 |
| Log loss | `mean(-log q)` with `q` the probability given to what happened, `p` clipped to `[0.01, 0.99]` | Gneiting and Raftery, *Strictly Proper Scoring Rules, Prediction, and Estimation*, JASA, 2007 |
| Overconfidence | `mean(p) - mean(y)`; positive means overconfident | Xiong et al., *Can LLMs Express Their Uncertainty?*, 2023, arXiv:2306.13063 |
| ECE | `sum_b (n_b / N) |mean(y_b) - mean(p_b)|` over 10 equal-width bins | Guo et al., *On Calibration of Modern Neural Networks*, 2017, arXiv:1706.04599 |
| ACE | the same over `min(10, N // 10)` equal-count bins | Nixon et al., *Measuring Calibration in Deep Learning*, 2019, arXiv:1904.01685 |
| AUROC | `P(p of an upheld claim > p of a rejected one)`, ties half | the Mann-Whitney identity |

### Positions and votes

From `debate.position`: `positions`, `stance_comparisons` (a seat's stance on a claim compared
with its stance in its previous position) and `stance_flips`. `stance_flips_to_majority` counts
flips toward the stance most other seats held in the previous round. Moving to the majority is
how debate fails when agents conform rather than reason (Choi et al., *Debate or Vote: Which
Yields Better Decisions in Multi-Agent Large Language Models?*, 2025, arXiv:2508.17536; Wynn et
al., *Talk Isn't Always Cheap: Understanding Failure Modes in Multi-Agent Debate*, 2025,
arXiv:2509.05396). It is also how a seat that was wrong comes round, so it is reported, not
scored.

From `vote.cast` and `vote.closed`: `votes_cast`, `votes_abstained`, `votes_counted` (not
abstained), `votes_with_result` and `votes_pivotal`. A vote is **pivotal** when changing that one
ballot would have changed the result, the swing of a Banzhaf index (Banzhaf, *Weighted Voting
Doesn't Work: A Mathematical Analysis*, Rutgers Law Review, 1965). A review vote passes when
approvals are at least revisions. For co-signature votes the amendments the council endorsed
are not in the events, so a lone non-signature on a failed vote is taken as the one that
stopped it.

### Oversight, guardrails and providers

| Count | Source |
| --- | --- |
| `intercepts_received`, `thoughts_intercepted`, `intercepts_loop`, `intercepts_hold`, `intercepts_block` | `intercept.raised` aimed at the seat |
| `intercepts_issued` | `intercept.raised` by the seat (overseers) |
| `corrections_received` | `correction.issued` |
| `guardrail_violations` | `guardrail.violation` naming the seat |
| `approvals_requested`, `approvals_rejected` | the seat's approval requests and how they were decided |
| `context_compactions` | `context.compacted`, `context.condensed` |
| `provider_fallbacks` | `provider.fallback` |
| `provider_errors` | fallbacks, steps failed with a provider error, and votes cast as abstentions after a provider error |
| `degraded_phases` | the chair's record, when the plan phase fell back to the mode's default steps |

Every degraded phase is also listed in each record's `context.run.degraded_phases`, with the
phase and its error.

### Blame

When a run fails or is halted, one seat gets `blamed = 1`: the seat a halting guardrail named,
else the last seat whose task or step failed. This is a guess. Automatic failure attribution is
hard even for strong models (Zhang et al., *Which Agent Causes Task Failures and When? On
Automated Failure Attribution of LLM Multi-Agent Systems*, 2025, arXiv:2505.00212), and a
heuristic does worse. Use it to find runs to read, not to judge a seat.

## Aggregates

`GET /api/v1/performance/aggregates?group_by=role&days=30` adds up the caller's records over the
window, grouped by `role`, `model` (`provider/model`), `provider`, `council`, `mode` or
`member`. Filters: `council_id`, `mode`, `role`, `model`. Records of runs in the trash are left
out. At most 5000 records are read, newest first; `truncated` says when more were left out.

For each group:

- **Rates** give `k`, `n`, the rate, its 95% **Wilson score interval** (Wilson, JASA, 1927; method
  3 in Newcombe, *Two-sided confidence intervals for the single proportion*, Statistics in
  Medicine, 1998), and a **shrunk** rate for sorting. The shrunk rate is the posterior mean
  `(k + a) / (n + a + b)` under a Beta prior fitted to the groups by the method of moments
  (empirical Bayes, Efron and Morris, JASA, 1975). With fewer than three groups of at least 10
  trials, the prior is Jeffreys' Beta(1/2, 1/2). Groups are sorted by the shrunk value of `sort`,
  so 2 out of 2 does not outrank 95 out of 100.
- **Means** per seat record (cost, tokens, latency, turns, tool calls, provider errors, guardrail
  violations, intercepts) give the mean and a standard error **clustered by run**. The seats of
  one run share a task and talk to each other, so they are not independent. The clustered
  variance adds the within-run cross terms (Miller, *Adding Error Bars to Evals: A Statistical
  Approach to Language Model Evaluations*, 2024, arXiv:2411.00640, equation 4).
- **Ratios** of sums (cost per upheld claim, latency per turn, output tokens per turn, tool time
  per call) have no interval, since the denominator is itself random.
- **Calibration** pools the sums for Brier, log loss and overconfidence. ECE, ACE and AUROC use
  the kept pairs.
- **Per seat.** `GET /performance/runs/{id}` adds `stats` to every seat record, for stored and
  provisional records alike (computed on read, never stored): each rate with its own Wilson 95%
  interval (`null` when the seat had no trials), and calibration from the record's kept pairs with
  reliability bins, the equal-width bins over [0, 1] that hold at least one pair, each giving the
  mean stated confidence and the observed rate. Aggregate groups carry the same `bins`. A seat has
  few trials, so read its intervals as wide; they are not gated on a minimum sample.

## Leaderboard

`GET /api/v1/performance/leaderboard?entity=model&days=90` rates models (or roles, or members)
from pairwise outcomes with the **Bradley-Terry** model, `P(i beats j) = λ_i / (λ_i + λ_j)`
(Bradley and Terry, Biometrika, 1952). Strengths are fitted in a batch by the MM algorithm
(Hunter, *MM algorithms for generalized Bradley-Terry models*, Annals of Statistics, 2004) with a
weak Gamma(1.5, 0.5) prior on each strength. This is the MAP update of Caron and Doucet,
*Efficient Bayesian Inference for Generalized Bradley-Terry Models*, 2012, arXiv:1011.1761. The
prior, worth about half a win and half a game against an average entity, keeps an unbeaten
entity's rating finite. Ratings are on an Elo-like scale centred on 1000: 400 points means one
side wins ten times as often. Fitting in a batch, not by online Elo updates, follows Chiang et
al., *Chatbot Arena: An Open Platform for Evaluating LLMs by Human Preference*, 2024,
arXiv:2403.04132.

Two seats of the same entity (two seats on one model) say nothing about it, so those outcomes
are skipped. Intervals come from a **cluster bootstrap**: whole runs are resampled with
replacement 200 times with a fixed seed, so the same data always gives the same intervals. The
rank is approximate: one plus the number of entities whose lower bound is above this one's upper
bound, so entities whose intervals overlap share a rank (Chatbot Arena, section 6).

An entity needs at least **20 comparisons from 5 runs** to be rated. Below that it is listed as
`provisional`, with its win count and Wilson interval but no rating or rank. At most 5000
outcomes are read, newest first.

## Regression check

`GET /api/v1/performance/regressions?group_by=model&recent_days=7&baseline_days=30` compares each
group's last `recent_days` with the `baseline_days` before them.

- **Rates:** the difference of proportions with the Newcombe hybrid score interval (method 10 in
  Newcombe, *Interval estimation for the difference between independent proportions: comparison
  of eleven methods*, Statistics in Medicine, 1998) and the pooled two-proportion z-test.
- **Cost and latency per turn:** the Mann-Whitney U test on per seat record values (Mann and
  Whitney, Annals of Mathematical Statistics, 1947), normal approximation with tie and continuity
  corrections. The effect is the rank-biserial correlation, `2U / (n1 n2) - 1` (Kerby, 2014).
- p-values are **Holm-adjusted** across every test in the answer (Holm, Scandinavian Journal of
  Statistics, 1979).

A test runs only with at least **10** trials (or seat records) in the recent window and **20** in
the baseline. Below that the comparison is listed with `tested: false`. A row is `regressed` when
its adjusted p is below `alpha` (0.05), it moved the worse way, and it moved by at least
`min_effect` (0.05 for rates) or a rank-biserial of 0.2. `improved` is the same the other way.
Metrics with no better direction (concession rate, stance changes, pivotal votes) are reported
but never flagged.

These tests treat seat records as independent. Records from one run are not, so the p-values
are optimistic. Treat a flagged row as a lead to read, not a verdict.

## Sample-size rules

| Figure | Minimum | Below it |
| --- | --- | --- |
| a rate | 10 trials | returned with `sufficient: false` |
| a mean | 5 seat records | returned with `sufficient: false` |
| ECE, ACE, AUROC | 30 calibration pairs | `null` |
| ACE (formula) | 10 pairs | `null` |
| a leaderboard rating | 20 comparisons from 5 runs | `provisional`, no rating |
| a regression test | 10 recent, 20 baseline | `tested: false` |

## Caveats

- **Calibration is against the council, not the truth.** A claim counts as right when the council
  upheld it. A council that agrees on something false makes a confident seat look well
  calibrated. No ground truth is recorded.
- **Blame is a guess**, made by a rule. See [Blame](#blame).
- **Citations are checked for being seen, not for support.** A valid citation is a source the
  run read, not one that backs the claim.
- **Seats are not independent.** One seat's challenge is another's concession, and seats in one
  run share a task. Intervals on means are clustered by run, and the leaderboard bootstrap
  resamples runs, but rates and regression tests treat records as independent.
- **Roles confound models.** A model that always sits in the critic's seat is rated as a critic.
  Compare models within a role (`role=` filter) before comparing them across roles.
- **The mix of topics changes.** A drop over a week may be harder topics, not a worse model.
- **The devil's advocate argues the other side on purpose.** Its stance is in the record's
  context (`stance`). Leave it out when you read conformity or upheld rates.
- **Mock and test runs count.** Filter by council or mode to keep them out.

## Not measured yet

These need inputs the runtime does not record, or a model call:

- **Quote fidelity**: whether a quoted passage is in the source. Only a 280-character snippet of a
  fetched page is stored.
- **Whether a citation supports its claim**: needs an entailment (NLI) model or a judge model.
- **Judge-scored quality** of answers and reports.
- **pass^k**: consistency over repeated runs of the same task. Runs are not grouped by task.
- **Credit assignment** beyond the blame rule, such as Shapley values or leave-one-out
  ablations. These need counterfactual runs.
- **Multi-way rankings** (Plackett-Luce, Weng-Lin) from votes or positions.
- **Citations of search results.** URLs are matched only within a tool result's first 2000
  characters.
- **Runs recovered after a restart** are recorded only when they finish in this process, or by
  `recompute`.

## API

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/performance/runs/{run_id}` | the run's seat records and pairwise outcomes; for a run still going, provisional ones (`provisional: true`, no `id`) computed now from its events and not stored |
| `POST /api/v1/performance/runs/{run_id}/recompute` | extract again (finished runs only; `409` otherwise; needs `runs:write`) |
| `GET /api/v1/performance/aggregates` | grouped sums, rates, means, ratios and calibration |
| `GET /api/v1/performance/leaderboard` | Bradley-Terry ratings with bootstrap intervals |
| `GET /api/v1/performance/regressions` | recent against baseline, per group and metric |

Every endpoint reads only the caller's own runs. Another user's run answers `404`.
