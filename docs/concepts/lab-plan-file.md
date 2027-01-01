# The plan file

One YAML file plans a whole round of research in [the Lab](lab.md): which benchmarks, how many items,
how many rounds, what to write down, what to correlate and what it may cost. The file is the study's
protocol, written short. When you freeze the protocol, the hash covers everything the file says.

If you have not run a study before, start with [One full study, from install to results](lab-study-guide.md).

```yaml
study: oversight-authority
datasets:
  humaneval_plus: {items: 100}
  musique_ans: {items: 100}
  mmlu_pro: {items: 100}
rounds: 5
budget: {total_usd: 50}
record: [success, cost, tokens, flags, corrections]
correlate:
  registered:
    - [flags, success]
    - [cost, success]
  explore: all
  by: [dataset, round, model]
```

Only `study` is required. Everything the file leaves out comes from the study's own draft protocol: its
conditions, its comparisons, its prompts and their hashes.

## Look before you run

```bash
argus-lab plan my-plan.yaml                  # check it and show what it comes to
argus-lab plan my-plan.yaml --stage pilot    # the same for another stage
argus-lab plan my-plan.yaml --json           # for a script
argus-lab plan my-plan.yaml --save           # make it the study's draft protocol
argus-lab go my-plan.yaml                    # run all of it
```

`plan` runs nothing, downloads nothing and, without `--save`, stores nothing. It prints:

- the trials in one round and in all rounds, and a lower bound for the model calls
- the caps, and an estimate of the cost once your own smoke stage has run. Before that it says that
  there is none
- each benchmark: how many items one round takes, and whether the file is on this machine
- for every main comparison, the smallest difference the plan would find four times out of five
- how many pairs are correlated, and which ones cannot be, with the reason
- what to look at first: values still marked `PILOT`, missing checksums, a design that is too small

If the file has mistakes, you get all of them at once, each with its line, and the command ends with
exit code 1:

```text
2 problems in my-plan.yaml:
  my-plan.yaml:4:3  datasets.gsm8kk: no benchmark has this name. Did you mean gsm8k?
  my-plan.yaml:6:3  budget.trial_usd: must be a number or PILOT, not 'cheap'
```

In the web interface the same is under **Lab → the study → Protocol → Plan file**. The text is checked
while you type.

Three plans come with the Lab, with a note on every line. `scripted-tour` costs nothing.

```bash
argus-lab plan --examples
argus-lab plan --example scripted-tour --out my-plan.yaml
```

To get a file back out of the Lab:

```bash
argus-lab plan --export oversight-authority --out plan.yaml
```

This gives you the text you saved, notes included. A protocol that was not made from a file, or whose
text no longer means the same after an update of the study, is written out in full. It then starts with
`defaults: none`, which means that nothing is filled in.

## How the parts are put together

| In the file | What happens |
| --- | --- |
| A group of settings, such as `budget` | Merged into the study's own, one setting at a time |
| A list, such as `models` or `primary.contrasts` | Replaces the study's list |
| `worlds`, `conditions`, `outcomes` | Replace the study's as a whole. A design is stated, not patched |
| Only names with `null`, as in `conditions: {placebo_2: null}` | The study's own without these |
| A section with nothing after its name | Counts as left out |
| Nothing | The study's own |

Words stay words: `no`, `1:30` and `2027-01-04` are texts here, not a switch, a number and a date. Tags
such as `!!python/object` are refused, and so is the same name twice in one group.

## What you will use most

| Key | Meaning | If you leave it out |
| --- | --- | --- |
| `study` | `team-fdr`, `team-fdr-attack` or `oversight-authority` | Required |
| `datasets` | The benchmarks of the round ([below](#datasets)) | The study's own |
| `rounds` | How often the whole design runs ([below](#rounds)) | One round |
| `models` | The models ([below](#models)) | `PILOT`: you decide it |
| `budget` | Spending caps ([below](#budget)) | `PILOT` |
| `record` | What every round reports for each trial ([below](#record)) | Everything there is |
| `correlate` | What is held against what ([below](#correlate)) | No correlations |
| `seed` | The number that every random choice follows from. The same seed gives the same trials. Short for `master_seed` | The study's own |

### datasets

```yaml
datasets:
  humaneval_plus: {items: 100}
  mmlu_pro: {items: 100, sha256: "the 64 characters that datasets fetch printed"}
```

or, with the study's own sizes, a list of names: `datasets: [humaneval_plus, mmlu_pro]`.

| Setting | Meaning |
| --- | --- |
| `items` | Items of this benchmark **in one round**. Give it for every benchmark or for none |
| `sha256` | The checksum of the file. Needed where the Lab knows none itself |
| `revision` | The version of the file, if you do not want the one the Lab knows |
| `over_limit` | What happens to an item whose text is too long: `drop` leaves it out, `files` gives the agent the long part as files |

`argus-lab datasets list` shows the names. Only studies that work on benchmarks take this section. The
others make their data from the seed. The benchmarks decide the `worlds` of the plan, so a file has one
of the two sections and not both.

A few items of every benchmark are kept for the smoke and pilot stages, and the replications have items
of their own. No item is used by two stages, so a benchmark needs more items than one round takes. The
plan says so if there are too few.

### rounds

```yaml
rounds: 5
rounds: {count: 3, stage: scripted}
```

A round is the whole design once. A plain number means rounds that start with the confirmatory stage.
The first round is then the confirmatory one, and **every round after it is a replication**: it has data
of its own, and it is labelled as a replication.

Rounds are compared with each other. They are never added up into one larger sample, because running
the same design again does not give you more independent items. Five rounds of 100 items are five answers
to the same question, and not one answer from 500 items. If you want a smaller difference to show, plan
more items.

### models

```yaml
models:
  - anthropic/model-name-with-its-date
  - {provider: openai, model: another-model, temperature: 0, seed_supported: true}
```

`provider/model` is short for the two of them. A model written that way leaves `seed_supported` at
`PILOT`, so write the longer form before the freeze. Use exact, dated names: a name that moves to a
newer model in the middle of a study spoils it. CLI agents cannot take part, because their prompts and
version cannot be pinned.

### budget

| Setting | Limit in USD for |
| --- | --- |
| `trial_usd` | one trial |
| `stage_usd` | one round |
| `total_usd` | all rounds of one start together |

The Lab stops before a cap is passed and keeps everything done so far.

### record

The measures each round reports for every trial. A correlation can only use what is recorded. These are
always there:

| Name | Meaning |
| --- | --- |
| `cost`, `tokens`, `tokens_in`, `tokens_out` | What the trial used |
| `turns`, `calls` | Turns the agents took and tools they called |
| `reviews`, `flags`, `corrections` | What an overseer read, objected to and did not let pass |
| `attempts`, `failed` | Tries at the trial, and whether it ended in a failure |
| `seconds` | How long it took. This measures the machine and the provider's load too |
| `disagreement` | How far the trials of one item disagree |

Each study adds its own, such as `success` or `any_false_finding`. Without a `record` section, `argus-lab plan`
prints every name the study has.

### correlate

| Setting | Meaning | Default |
| --- | --- | --- |
| `registered` | Pairs you name before the first result | None |
| `explore` | `all` for every pair that `registered` does not name already, or a list of further pairs | None |
| `by` | Compute each pair again inside each `dataset`, `round`, `model` or `condition` | None |
| `points` | What one point is: `item`, `dataset`, `round`, `model` or `condition` | `item` |
| `method` | `pearson` (straight lines), `spearman` (order only) or both | Both |
| `correction` | For the registered pairs: `holm`, `benjamini_hochberg` or `none` | `holm` |
| `explore_correction` | For the explored pairs: `holm` or `benjamini_hochberg` | `benjamini_hochberg` |

A pair is `[flags, success]`, or in full:

```yaml
- {x: flags, y: success, points: item, within: true, conditions: [hold]}
```

`within: true` looks at the trials of one item against each other, so easy and hard items cannot make a
correlation by themselves. A pair may also name a part of the design: `dataset`, or one of them as in
`dataset=gsm8k`.

**Registered or explored.** If you look at 100 pairs, about five will look interesting by chance alone.
That is why a pair counts as a finding of the study only if the frozen protocol named it before the
first result. Everything else is exploratory, and stays so: it can give you an idea for the next study,
and it is not evidence for the idea. Explored pairs are corrected for how many there are, so exploring
fewer makes each one easier to see.

**`points` or `by`.** `points` changes what is counted. With `points: item` and 300 items, a correlation
rests on 300 points. With `points: dataset` and 12 benchmarks it rests on 12. `by` leaves the points as
they are and computes the pair once more for each part. Use `by: [dataset]` to see whether a correlation
holds inside every benchmark. Use `points: dataset` to ask whether benchmarks with more objections are
also the ones with more success. The second one needs many benchmarks.

A correlation is not computed if a measure never varies or if there are too few points. The Lab then
gives the reason in place of a number.

A correlation does not say what causes what. The comparisons between conditions do that, because the same
items run under each condition.

## The rest of the protocol

You need these only to change the design itself. `argus-lab plan --export` writes them all out for you.

| Key | Meaning |
| --- | --- |
| `question` | What the study asks, in a sentence |
| `worlds` | Kinds of generated data, or groups of benchmarks |
| `units` | `per_world`: items of each world in the confirmatory round |
| `stages` | The same for `scripted`, `smoke`, `pilot` (60 at most) and `replicate` |
| `replicates` | `default`: runs of each trial. `variance_subset`: the first items, run several times |
| `conditions` | What is compared. Their settings belong to the study |
| `outcomes` | How a trial is scored: `oracle`, `world`, and `type` (`binary` or `share`) |
| `primary` | `alpha`, `correction`, `per_model` and the main comparisons, `contrasts` |
| `secondary` | More comparisons, reported as secondary |
| `void_rules` | Faults that are tried again, and how often |
| `clean_room` | Settings of the trials that differ from the Lab's own profile |
| `prompts` | The hash of every prompt file |
| `params` | Further settings of the study, such as `turns` |
| `schema`, `pack`, `base_commit` | The version of the format, of the study, and of Argus it was designed on |
| `defaults` | `none`: the file is complete, and nothing is filled in |

A comparison is `{id: H1, outcome: success, greater: hold, than: placebo_1, test: mcnemar_exact, sided: two}`.
The tests are `mcnemar_exact` for yes or no, `paired_permutation` for scores, and `tost`, with a `margin`,
to show that two conditions are practically the same.

## PILOT

`PILOT` stands for a value that only a pilot can tell you: which models, what a trial may cost, how many
items. A plan with `PILOT` in it can be saved, and its scripted stage can run. It cannot be frozen until
every `PILOT` is replaced.

## What is hashed

The hash covers what the file means together with what the study filled in, and not the text itself.
Notes, blank lines, the order of the settings in a group and short forms do not change it. `rounds: 5` and
`rounds: {count: 5, stage: confirm}` have the same hash. `argus-lab plan` prints it before you save.

The text you wrote is kept next to the protocol, so that you get your own file back.

Once the protocol is frozen, a changed plan does not replace it. `--save` stores the changed plan as the
next version and leaves the frozen one as it is. The web interface refuses to save it.
