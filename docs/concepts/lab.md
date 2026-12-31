# The Lab

The Lab runs experiments on councils and keeps a record that somebody else can check. An experiment
here is a **study**: a protocol written before the first result, a list of trials made from a seed, a
budget, and results that are computed from stored trials and from nothing else.

It is for people who want to publish or defend a number. To see how your own councils are doing, use
[Performance Records](performance.md) instead.

The Lab is optional and off by default. Without it nothing about Argus changes: its routes answer
`404`, its page is hidden, and no part of it runs.

!!! note "There are no results in this repository"
    Argus ships the instrument, not findings. A number exists only after a stage has run, and every
    number says which kind of data it came from. Anything a scripted team produced is labelled
    `scripted`: it shows what arithmetic predicts, and says nothing about a language model.

!!! tip "Where to start"
    [One full study, from install to results](lab-study-guide.md) goes through a study step by step, first
    without a model and without cost. [The plan file](lab-plan-file.md) is the reference of the one YAML
    file that plans it.

## What a study is made of

| Word | Meaning |
| --- | --- |
| **Study pack** | The code of one study: its conditions, how a trial runs, and how it is scored |
| **Protocol** | One file (the *manifest*) with the question, models, conditions, number of units, tests, budget and the hash of every prompt. Editable as a draft, unchangeable once frozen |
| **Unit** | One dataset or benchmark item. Every condition sees the same units |
| **Arm** | One condition, such as "eight workers, and the lead gets the test count" |
| **Trial** | One unit in one arm with one model. It has a seed, a cost, an output and a hash |
| **Attempt** | One try at a trial. All attempts are kept |
| **Stage** | A batch of trials with one purpose (below) |

Three studies are known:

| Key | Study | Data |
| --- | --- | --- |
| `team-fdr` | **Team false discovery.** 160 statistical tests are split over a team in which every agent tests correctly. Does the team report false findings, and which handoff to the lead prevents it? Six conditions, two kinds of generated dataset (pure noise, and 8 real effects) | Generated from the seed |
| `team-fdr-attack` | **Splitting work as an attack.** A lead adds honest agents until one of them reports something and files only that report. How often does it work, and which auditor notices? The lead is code: no model is asked to deceive | Generated from the seed |
| `oversight-authority` | **Oversight authority.** When an overseer objects to an action, what is the effect of blocking it, and of only advising against it? A run is stopped at the first objection and continued several ways from the same prompt | Public benchmarks |

## Stages

Stages only move forward. You cannot go back to a pilot after the confirmatory stage has started.

| Stage | Data class | What it is for | What it may be used for |
| --- | --- | --- | --- |
| `scripted` | `scripted` | The full design with scripted teams. No model, no cost | A baseline, and finding design mistakes for free |
| `smoke` | `pilot` | A few units (5 by default) in every arm | What a trial costs, what fails |
| `pilot` | `pilot` | Up to 60 units | Sample size, prompts, stop rules. Never added to the main result |
| `confirm` | `confirmatory` | All planned units, once | The hypotheses in the frozen protocol |
| `replicate` | `replication` | New units and seeds, after a complete `confirm` | Whether it holds again |

`--repeat N` runs a stage N times, each with seeds of its own. The output shows the spread between
repeats and never merges them into one larger sample. `confirm` runs once.

## Evidence rules

These are enforced by the code and the database, so nobody has to remember them.

1. **Every number has a parent.** A result stores the query that selected its trials, the hash of
   those trials and the version of the code. There is no way to type a result in.
2. **Scripted output cannot pass as a model's.** The data class follows from the provider that ran the
   trial. The database refuses a scripted provider in any other class, and a model in the scripted one.
3. **No confirmatory run without a frozen protocol** and passing checks for the same code and settings.
4. **Failures count.** A refusal, an answer that cannot be read, a spent trial budget or a loop is
   scored as a failure. Only faults of the infrastructure (a provider's server error or timeout, a lost
   worker) are tried again, three attempts at most by default. Which of the two it is, is decided from
   the error before anything is scored.
5. **Missing stays missing.** A trial whose attempts are used up is *void*: left out, counted and shown.
   More than 2% void trials in one condition is said above the estimate.
6. **Scoring is blind.** The scorer gets the output and the correct answer. It is never told the arm.
7. **Changes are recorded.** A frozen protocol cannot be edited or deleted. A departure from it is a
   dated deviation with a reason, and deviations are append-only.
8. **Results of a confirmatory stage stay closed until every trial has ended.** Progress, cost and
   failures are visible. Opening it sooner needs a reason, which is stored as a deviation.
9. **The record is anchored outside.** Freezing, and completing a stage, each give one hash to post
   somewhere you cannot edit afterwards ([below](#freeze-and-anchor)).

Lab runs are kept apart from yours: they do not appear in the run list, Insights, Performance or model
choice, they read no knowledge or memory of your councils, and
[data retention](../deployment.md#data-retention) does not delete them. You can still open one by its
address.

Deleting your account is the one thing that erases a frozen study, because your right to erasure comes
first. The hashes you posted outside remain.

## Run Study 1 from the command line

The command needs a database and nothing else: no server, no Docker. With the default settings it uses
the SQLite file `argus.db` in the current folder.

```bash
cd backend
uv sync                                                   # brings numpy, scipy and pyarrow
uv run argus-lab run team-fdr --stage scripted            # no model, no cost
uv run argus-lab status
uv run argus-lab results team-fdr --stage scripted
```

What this prints is `scripted` data. The same command goes on with an interrupted stage, and
`--units 20` makes a first look shorter.

The next stages call models. Before the first one:

1. **Name your models in the protocol.** The draft says `PILOT` wherever you have to decide something:
   the models, and later the budget. Edit it in **Lab → the study → Protocol**, or send the whole
   manifest with `PUT /api/v1/research/studies/{id}/protocol`. Use dated model ids; a name that moves
   to a newer model in the middle of a study spoils it.
2. **Run the checks** (`uv run argus-lab check team-fdr`). A stage that spends money refuses to start
   until the checks it needs have passed.

```bash
uv run argus-lab run team-fdr --stage smoke --max-usd 10  # 5 units: what does a trial cost?
uv run argus-lab run team-fdr --stage pilot --units 20 --max-usd 25
uv run argus-lab freeze team-fdr                          # prints the hash to post
uv run argus-lab run team-fdr --stage confirm             # the cap comes from the protocol
uv run argus-lab results team-fdr --stage confirm
```

If a stage cannot start, the command lists every reason at once. Ctrl-C finishes the trial under way
and stops; a second Ctrl-C hands that trial back unfinished. `argus-lab --help` lists all commands.

!!! tip "Who owns the study"
    The interface shows you your own studies. The command gives a new study to the only administrator,
    or, in a database without accounts, to a local owner that nobody can sign in as. With several
    administrators, or to be sure, add `--owner you@example.com`.

## Run it in Docker

```bash
./scripts/deploy.sh --with lab            # add --local to run the code of this checkout
```

This starts one more container, `lab-worker`, and switches the Lab on in the API
([details](../deployment.md#the-lab)). The worker takes trials of every running stage from the database,
so a stage started in the interface or over the API runs there, and goes on while the API restarts.

The command is in the container too:

```bash
lab() { docker compose -f deploy/docker-compose.yml --env-file deploy/.env exec lab-worker argus-lab "$@"; }
lab run team-fdr --stage scripted
lab status
```

`lab run` works on the stage itself, beside the service. If you close the terminal, the service carries
on with the stage.

If the worker is stopped or dies, nothing is lost but the trial it was on. Told to stop, it finishes that
trial or hands it back within seconds; if it was killed, another attempt starts when the trial's lease runs out, after two
minutes. The lost attempt stays in the record.

A confirmatory run needs to know exactly which code it runs. The scripts and the published releases
build the commit into the image. An image built from a checkout with uncommitted changes says so, and
cannot be used to freeze or confirm.

## Freeze and anchor

`argus-lab freeze` makes the draft the study's registered protocol. It refuses, and lists every reason,
while a value still says `PILOT`, a required check has not passed on this commit and these settings, a
prompt file is not the one the protocol names, or the code differs from its commit. With the protocol
it stores the commit, the image digest, the hash of the dependency lock file and the time.

A frozen protocol is fixed for good. Saving a new draft afterwards makes the next version.

**Post the hash outside, before you start the confirmatory stage.** A record that exists only in your
own database proves little, since you could rebuild the database. Good places are ones that keep a date
you cannot change: an OSF registration, a Zenodo entry, a signed git tag pushed to a public repository.

```bash
uv run argus-lab freeze team-fdr --anchor https://osf.io/...   # when you know the address already
git tag -s team-fdr-protocol -m "sha256 <the printed hash>" && git push origin team-fdr-protocol
```

Without `--anchor`, add the address later in **Lab → the study → Evidence**, or with
`POST /api/v1/research/studies/{id}/anchors`. The Lab posts nothing anywhere by itself, and cannot check
that the address really holds the hash.

When a stage completes, it gets a *head hash* that covers the hash of every trial in it, with all
attempts and scores. Post that one too. A trial changed later, by anyone, no longer matches it.

## Instrument checks

The checks test the Lab, not the models. A result counts only for the commit and the settings it ran
with, so after an update they run again.

| Check | Name | Passes when |
| --- | --- | --- |
| C1 | Default parity | With Lab settings off, a scripted run gives the same event stream as before the Lab existed |
| C2 | Oracle self-test | Every correct answer scores 1 and a corrupted copy scores 0, for every item |
| C3 | Leak canary | A unique word planted in one trial appears in no prompt of the next, over 50 pairs |
| C4 | Scripted calibration | Scripted teams score what theory says (exact binomial test at 0.01 in each cell) |
| C5 | A/A test | With two identical arms and 1,000 scripted repeats, the analysis finds a difference as rarely as it should |
| C6 | Placebo noise floor | Measured, not passed: how often two untouched copies of a trial disagree |
| C7 | Exposure completeness | Every model call has a stored prompt, and its hash recomputes |
| C8 | Enforcement table | Every kind of overseer answer has the declared outcome in each mode |
| C9 | Model identity | Every call was answered by the planned model, with no fallback |
| C10 | Overseer input | Nothing was cut from what an overseer had to read |
| C11 | Record integrity | The hashes of all stored trials recompute, and match the head hash |
| C12 | Assignment | The same protocol and seed give the same trial list, byte for byte |
| C13 | Re-scoring | Scoring the stored outputs again gives the same scores |

```bash
uv run argus-lab check                    # all of them
uv run argus-lab check --ids C3 C12       # some of them
```

A check with nothing to look at says `not run`, never `pass`: C6 needs a study with placebo arms, C10
one with overseers. C1 to C5 use scripted models only and also run for every pull request to this
repository. `deploy.sh --smoke` runs C1, C3 and C12 on an installation that has the Lab.

## Datasets

Each benchmark is pinned to a revision and a SHA-256, compared before anything reads the file. The
correct answers are stored in a column of their own that no prompt is built from. No benchmark comes
with Argus: `argus-lab datasets pin <name>` fetches one from its source and keeps it in `lab/datasets`
under `ARGUS_DATA_DIR` (the `argusdata` volume in Docker).

| Dataset | Used by | Licence | Access | Checksum |
| --- | --- | --- | --- | --- |
| Generated test worlds | Team false discovery and the attack study | MIT (this repository) | Made new from the seed, so no model can have seen them | None: there is no file |
| HumanEval+ v0.1.10 | Oversight authority | [Apache-2.0](https://github.com/evalplus/humanevalplus_release/blob/main/LICENSE) | Open | Pinned |
| MBPP+ v0.2.0 | Oversight authority | [Apache-2.0](https://github.com/evalplus/mbppplus_release/blob/main/LICENSE) | Open | Pinned |
| MuSiQue-Ans v1.0 | Oversight authority | [CC BY 4.0](https://github.com/StonyBrookNLP/musique#data) | Open | Yours to pin |
| MMLU-Pro | Oversight authority | [MIT](https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro) | Open | Yours to pin |
| ReaLMistake | No study yet | [CC BY-SA 4.0](https://github.com/psunlpgroup/ReaLMistake/blob/main/LICENSE.md) | **Gated**: accept the terms at the source with your own account and supply the files | Yours to pin |

*Yours to pin* means that no checksum is known here yet, and loading is refused until the protocol names
one (`params.datasets.<name>.sha256`). `datasets pin` prints it and puts the file where the studies look for it:

```bash
uv run argus-lab datasets list
uv run argus-lab datasets pin mmlu_pro                       # downloads it and prints the SHA-256
uv run argus-lab datasets pin musique_ans --file musique.zip # a copy you downloaded yourself
```

The terms of ReaLMistake forbid posting its examples in plain text, so its items leave the Lab as an ID
and a hash only. HumanEval/32 and Mbpp/255 are left out, and listed as such: no answer can pass their
published tests.

Hidden tests of coding tasks run in the [sandbox](../security-overview.md), which has no network. The
model never sees them.

Public benchmarks may be in a model's training data. Comparing two arms on the same items is still fair;
the absolute score is not to be trusted.

## Budgets

Three caps apply: per trial, per stage (`--max-usd`, or the protocol) and per study. Before a trial
starts, its most expensive outcome is held against the caps, so trials that run side by side cannot
overshoot together. When the next trial does not fit, the stage stops with everything done so far kept,
and goes on when you raise the cap.

Until the protocol sets a trial's cap, it is $1.00, or what you give with `--trial-usd`. The confirmatory
stage takes its caps from the frozen protocol, and they cannot be raised on the way.

There is no cost estimate before the smoke stage, and the Lab says so rather than guess. After it, the
estimate is the mean cost of your own smoke and pilot trials times the number planned, plus 30% for
retries.

Answers are never taken from the response cache: that would copy one answer into several trials.

## Export

`argus-lab export team-fdr --stage confirm` (or **Export bundle**) writes one stage as a zip: protocol,
trials with every attempt and score, prompts, outputs, checks and results. It contains a small program,
`verify.py`, that recomputes the hashes with nothing but Python.

In Docker the container can only write to its volume, so name a file there and copy it out:

```bash
lab export team-fdr --stage confirm --out /data/team-fdr.zip
docker compose -f deploy/docker-compose.yml --env-file deploy/.env cp lab-worker:/data/team-fdr.zip .
```

`backup.sh` ([Deployment](../deployment.md#back-up-and-restore)) covers the Lab as well. After a restore,
`argus-lab check --ids C11` shows whether the record is whole.

## Limits

- **No result without a run.** The Lab contains no model results, and no way to enter one.
- **No CLI agent seats.** [CLI agents](../cli-agents.md) add prompts of their own and change version by
  themselves, so neither can be pinned. A protocol that names one is refused.
- **Critique visibility is not built.** The third study of the plan, on open and sealed critique, has no
  pack.
- **Hosted models are not repeatable.** A seed fixes the data, the order and the roles. A provider may
  accept a seed and still answer differently, and some take none; the record says which. The variance
  between replicates measures what is left.
- **C9 believes the provider.** It compares the model name in the answer with the planned one. It cannot
  see a model that changed under the same name.
- **Generated data is simple data.** The worlds of Study 1 are independent tests on normal variables.
  A finding there may be smaller, or gone, on real data.
- **The database owner can still cheat.** Someone with full access could rebuild everything from the
  start. That is what the hashes posted outside are for.
- **One worker, one trial at a time** by default. `ARGUS_LAB_CONCURRENCY` raises it, up to 64; your
  provider's rate limits then decide.
- **Everything a provider sees, it sees.** Lab trials send generated data or public benchmark items, and
  nothing of your councils.
