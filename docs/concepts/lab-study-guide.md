# One full study, from install to results

This page takes you through one study in the order you would do it: first for free, then with a model.
You need to know Docker and a shell. You do not need statistics, and every word that comes from there is
explained where it first shows up.

The short version, once the plan is ready:

```bash
argus-lab go my-plan.yaml
```

`go` saves the plan, downloads the open benchmarks it needs, runs the checks, runs the rounds, computes
the results and the correlations and writes the export. If it is interrupted, the same command carries
on where it stopped. The steps below are what it does, one at a time. Go through them once with the free
example, so that you know what you are looking at.

| You will meet | It means |
| --- | --- |
| **Item** | One task of a benchmark, or one generated dataset |
| **Condition** | One way of running an item, such as "the overseer blocks" or "the overseer only watches" |
| **Trial** | One item under one condition with one model |
| **Round** | The whole design once |
| **Stage** | What a round is for: practice (`scripted`, `smoke`, `pilot`) or the result (`confirm`, `replicate`) |

## 1. Switch the Lab on

=== "Docker"

    ```bash
    ./scripts/deploy.sh --with lab
    lab() { docker compose -f deploy/docker-compose.yml --env-file deploy/.env exec lab-worker argus-lab "$@"; }
    lab status
    ```

    Put `lab` in place of `argus-lab` in all commands below. The container sees only its own files. Copy a
    plan in with
    `docker compose -f deploy/docker-compose.yml --env-file deploy/.env cp my-plan.yaml lab-worker:/data/`
    and name it as `/data/my-plan.yaml`.

=== "From the source"

    ```bash
    cd backend
    uv sync
    uv run argus-lab status
    ```

    Put `uv run argus-lab` in place of `argus-lab` below. The database is the file `argus.db` in this
    folder.

In the web interface, **Lab** appears in the menu. If it does not, an administrator can switch it on
under **Settings → Features** ([details](../configuration.md#optional-features)).

## 2. Write the plan

Start from an example. The first one is free: a scripted team answers in place of a model.

| Command line | Web interface |
| --- | --- |
| `argus-lab plan --examples` | **Lab → Studies**: create *Oversight authority* |
| `argus-lab plan --example scripted-tour --out my-plan.yaml` | **Protocol → Plan file**: choose an example, or upload a file |

Open the file and read it. Every line has a note. [The plan file](lab-plan-file.md) explains every
setting.

## 3. Look at it before anything runs

| Command line | Web interface |
| --- | --- |
| `argus-lab plan my-plan.yaml` | The panel beside the text, updated while you type |
| `argus-lab plan my-plan.yaml --save` | **Save as draft** |

Look at three things:

- **The number of trials.** This is what you pay for: items × conditions × models × rounds.
- **The smallest difference that would be found.** Say it is 9 points. If blocking raises success from 70%
  to 79%, this plan finds it four times out of five. If the real difference is 3 points, this plan will
  probably miss it, and a result of "nothing found" will not mean that there is nothing. If that matters
  to you, plan more items. More rounds do not help here.
- **Look at this first.** These are the things that are missing or that you may regret later.

## 4. Get the benchmarks

The scripted stage reads no benchmark, so skip this for the free tour.

| Command line | Web interface |
| --- | --- |
| `argus-lab datasets list` | **Lab → Benchmarks** |
| `argus-lab datasets fetch --study oversight-authority` | **Download** beside each one, or all at once |
| `argus-lab datasets pin NAME --file PATH` | For the few that you have to download yourself |

Each file is compared with a checksum, so that everybody who repeats the study has the same data. Where the
Lab knows no checksum yet, `fetch` prints the one of the file it got. Copy it into the plan as `sha256`
and save the plan again.

## 5. The scripted stage: a rehearsal for free

| Command line | Web interface |
| --- | --- |
| `argus-lab go my-plan.yaml` | **Trials → Run a stage**: choose Scripted, give the number of rounds and start |
| `argus-lab rounds run oversight-authority --stage scripted --rounds 3` | The same |
| `argus-lab rounds status oversight-authority` | **Trials → Rounds** |
| `argus-lab rounds results oversight-authority` | **Results** and **Correlations** |

Every page and file now has numbers in it, all labelled `scripted`. They come from a table of chances and
say nothing about a language model. Use them to find out what the results will look like, and to notice
what you forgot to record. The plan can still be changed freely.

## 6. The checks

The checks test the Lab and not the model: does the scorer give right answers the right mark, does anything
leak from one trial to the next, does the analysis stay quiet when there is nothing to find?

| Command line | Web interface |
| --- | --- |
| `argus-lab check oversight-authority` | **Lab → Checks → Run all checks** |

A stage that costs money does not start until the checks it needs have passed. They count only for the
code and settings they ran with. After an update, or after a change to the models or the design, run them
again. Some have nothing to look at before the first trial with a model. They say `not run`, and you run them
again after the next step.

## 7. Smoke: what does a trial cost?

Now take the plan you really want. `study-1-team-false-discovery` and `study-2-many-datasets` are good
starts. Name your models in it, save it, and run the checks again, because the models changed. The
[API key of the provider](../configuration.md) must be set up.

| Command line | Web interface |
| --- | --- |
| `argus-lab run oversight-authority --stage smoke --max-usd 10` | **Trials → Run a stage → Smoke**, with a cap |

This is the first step that costs money. It runs a handful of items under every condition. The Lab never
spends more than the cap. Afterwards `argus-lab plan my-plan.yaml` shows an estimate for the whole plan,
worked out from what your own trials cost.

If many trials failed, find out why now. A failure counts as a wrong answer in the real run.

## 8. Pilot: is the plan big enough?

| Command line | Web interface |
| --- | --- |
| `argus-lab run oversight-authority --stage pilot --units 20 --max-usd 25` | **Trials → Run a stage → Pilot** |
| `argus-lab results oversight-authority --stage pilot` | **Results** |
| `argus-lab check oversight-authority` | **Lab → Checks** |

The pilot is there to fix the plan. Its data is never added to the result, so you may look at all of it.
Use it to decide:

- **The caps.** What did the most expensive trial cost? Leave some room above that for `trial_usd`.
- **The number of items.** How often did the conditions disagree on an item? The plan assumed 24%. If it is
  more, you need more items for the same difference.
- **Whether to go on.** If the overseer hardly ever objects, there is nothing to compare. Change the study
  now.

## 9. Replace every PILOT

Put the numbers into the file. `argus-lab plan my-plan.yaml` lists what is still `PILOT`. Save the plan and
run the checks once more, because a new cap or model changes the settings they ran with.

This is the last moment to change the question, the conditions, the comparisons, the number of rounds and
the registered correlations. Ask yourself for each registered pair: would I have named it without having
seen the pilot?

## 10. Freeze, and post the hash

| Command line | Web interface |
| --- | --- |
| `argus-lab freeze oversight-authority` | **Protocol → Freeze** |

The protocol can no longer be changed, by you or by anyone. The command prints a hash, a fingerprint of
the whole plan. **Post it somewhere you cannot edit afterwards, before you start the next step**: an
[OSF](https://osf.io) registration, a Zenodo entry, or a signed git tag on a public repository. It is your
proof that the plan came before the results. A date in your own database proves nothing, because you could
change it.

Then tell the Lab where it is: **Evidence**, or `--anchor ADDRESS` when you freeze.

If the freeze is refused, you get all reasons at once: a `PILOT` that is left, a check that has not passed, or
code that differs from its commit.

!!! warning "`go` does not decide this for you"
    `argus-lab go` runs a confirmatory plan only when the protocol is frozen. Freezing and posting the hash
    are yours.

## 11. Confirm, with rounds

| Command line | Web interface |
| --- | --- |
| `argus-lab go my-plan.yaml` | **Trials → Run a stage**: choose Confirmatory, give the number of rounds and start |
| `argus-lab rounds run oversight-authority --stage confirm` | The same |
| `argus-lab rounds stop oversight-authority` | **Stop after this round**, or **Stop now** |
| `argus-lab rounds add oversight-authority 2` | **Add rounds** |

Round 1 is the confirmatory one. The rounds after it are replications with items and seeds of their own.
The number of rounds comes from the plan.

While a round runs you see progress, cost and failures, and **no result**. That is on purpose: somebody who
sees the results early is tempted to stop at a good moment. The result opens when the last trial of the round
has ended.

You can press Ctrl-C, restart the machine or run into the cap. Everything done so far is kept, and the same
command goes on. The number of items in a confirmatory round cannot grow after it has started. More rounds are
possible, as further replications, and going beyond the frozen plan needs a reason that is written down.

## 12. Read the results

| Command line | Web interface |
| --- | --- |
| `argus-lab results oversight-authority --stage confirm` | **Results** |
| `argus-lab rounds results oversight-authority` | **Results → All rounds** |

Read them in this order:

1. **The registered comparisons of round 1.** Each has a difference, an interval and a p value. The interval
   is the range of differences that fit the data. If it contains 0, the data also fits "no difference". The p
   value says how often chance alone would give a difference this large. Use the adjusted one, which takes
   into account that there are several comparisons.
2. **The same comparisons in the other rounds.** Do they point the same way, and are they about the same
   size? That is what the rounds are for. The page and the command show the lowest, the highest and the
   standard deviation (*SD*, how far a round usually is from the average). If the SD is as large as the effect
   itself, one round alone could have told you almost anything. Do not average the rounds into one p value, and do
   not add their items up.
3. **By benchmark.** Does the difference come from all benchmarks, or from one? With few items in each
   benchmark these numbers jump around a lot, so read the line under the chart first. It tests whether the effect
   differs between the benchmarks by more than chance. Benchmarks of different kinds (code, text, arithmetic)
   differ in the kind of task as well, so such a difference does not say which of the two it is.
4. **What is missing.** Trials that could not be run are shown above the result when there are more than 2% of
   them.

"Not found" is a result as well. The page shows it with its interval, so that a reader can see which
differences are ruled out.

## 13. Read the correlations

| Command line | Web interface |
| --- | --- |
| `argus-lab correlate oversight-authority` | **Correlations → Compute the planned ones** |
| `argus-lab correlate oversight-authority --list` | The list of measures on that page |
| `argus-lab correlate oversight-authority --pair flags:success --by dataset` | Pick measures, then **Correlate these** |
| `argus-lab correlate oversight-authority --all --rounds` | Choose all rounds, then **Correlate everything** |

The trials keep everything that was measured, so you can ask for a new correlation months later and nothing
runs again. What you add after the freeze is exploratory. The command reads the confirmatory stage unless you
give another `--stage`.

A correlation of 1 or -1 is a perfect line, and 0 is none.

- **Registered** pairs are results of the study.
- **Exploratory** pairs are ideas for the next one. If you write about them, call them exploratory.
- A pair **without a number** says why. A measure that never varied, for example, has no correlation.

A correlation between cost and success does not mean that spending more helps. Hard items may cost more and
fail more often. Look at the same pair inside each benchmark and among the trials of one item before you
write a sentence about it.

## 14. Export, and have it checked

| Command line | Web interface |
| --- | --- |
| `argus-lab export oversight-authority --stage confirm --out study.zip` | **Evidence → Export bundle** |
| `argus-lab rounds export oversight-authority` | **Results → All rounds → Export all rounds** |

The zip has the plan, every trial with its output and score, the prompts, the checks and the results. It also
has a small program that somebody else can run without Argus:

```bash
unzip study.zip && cd oversight-authority-confirm-r0
python3 -I verify.py
```

It recomputes the hashes of all trials and compares them. In the file with all rounds, every round is a complete
bundle in a folder of its own, and `rounds/` holds the comparison between them. Inside a bundle, `data/` has the
trials and everything measured as plain tables, `tables/` has LaTeX and CSV for the thesis, and `analysis/` has R
scripts that compute the same numbers a second way. Post the head hash of each finished round next to
the hash of the protocol. Put the zip where your readers can get it, for example on Zenodo, and cite it in the
thesis.

## Before you write it up

- Say how many rounds you ran, and report all of them.
- Give the number of items as the sample size, not the number of trials.
- Keep registered and exploratory apart, in the text and in the tables.
- List the deviations. The export has them.
- Name the exact models and the dates. The same name may be another model next year.
- Public benchmarks may be in a model's training data. The comparison between conditions is still fair, and
  the plain score is not to be trusted.
