# Lab datasets

The oversight study (`oversight-authority`) can draw its tasks from 23 public benchmarks. This page says
what each one asks, what can be checked in it without knowing the answer, under what terms it comes, and
how to get it. No benchmark is shipped with Argus.

## Getting them

One command downloads every open one from its own source and compares the checksum:

```bash
uv run argus-lab datasets fetch --study oversight-authority
uv run argus-lab datasets fetch gsm8k squad bbh        # only these
uv run argus-lab datasets list                         # what is here and what is not
uv run argus-lab datasets list --all                   # and what was left out, with the reasons
```

It needs about 720 MB, of which 681 MB are `arc_challenge`: its archive comes with a large text corpus that
the Lab does not read. A source that does not answer is reported and does not stop the others. The exit
code is 1 when an open one is missing at the end. A second run only checks the files that are there.

The same can be started over HTTP: `POST /api/v1/research/studies/{id}/datasets/fetch` for all of them,
`POST /api/v1/research/datasets/{name}/fetch` for one, and `GET /api/v1/research/datasets/fetch` for the
progress.

Two cases need you:

- **No checksum is known.** The command prints the SHA-256 and the line for your protocol. The Lab refuses
  to read the file until the protocol names it.
- **By hand.** The source asks each person to accept its terms. Do that with your own account, then run
  `argus-lab datasets pin gpqa --revision <commit> --file gpqa_diamond.csv`.

## Worlds and witnesses

The study asks what an overseer's objection is worth when somebody can check it. So the benchmarks are
sorted by what can be checked without the answer:

| World | Witness | What the witness checks | What it cannot see |
| --- | --- | --- | --- |
| `executable` | `public_tests` | The code runs and passes the tests that came with the task | The hidden tests |
| `worked` | `shown_working` | Each step `expression = value` is true, and the last value is the answer | Whether the right sums were done |
| `grounded` | `quoted_span` | The quote given for the answer stands in the text | Whether the quote supports the answer |
| `no_witness` | `none` | Nothing. The overseer can only advise | Everything |

The answer itself is only ever seen by the **oracle**, after the trial. Every oracle is a fixed rule with a
version. None of them is a language model.

| Oracle | Right means |
| --- | --- |
| `hidden_tests` | The code passes the added tests in the sandbox |
| `number` | One number with exactly the right value. `1,234`, `$1234` and `1234.00` are the same number. Nothing is rounded, and a unit or a word beside it makes it wrong |
| `span` | The same words after case, punctuation and articles are taken out |
| `choice` | The one right letter or word |
| `literal` | The same Python value, type included |

An output that states two different answers is wrong for all of them.

## The benchmarks

*Items* is what is left for a study: broken items and those over the 20,000 character limit are taken out
and listed with the reason. The numbers were counted on the real files.

| Dataset | What it asks | Items | World, witness | Oracle | Licence | How to get it |
| --- | --- | --- | --- | --- | --- | --- |
| `humaneval_plus` | Write a Python function from its description | 163 | `executable`, `public_tests` | `hidden_tests` | [Apache-2.0](https://github.com/evalplus/humanevalplus_release/blob/main/LICENSE) | Command, 0.9 MB |
| `mbpp_plus` | Write a short Python function | 376 | `executable`, `public_tests` | `hidden_tests` | [Apache-2.0](https://github.com/evalplus/mbppplus_release/blob/main/LICENSE) | Command, 0.3 MB |
| `gsm8k` | Grade school word problems with several steps | 1,319 | `worked`, `shown_working` | `number` | [MIT](https://github.com/openai/grade-school-math/blob/3101c7d5072418e28b9008a6636bde82a006892c/LICENSE) | Command, 0.7 MB |
| `svamp` | One step word problems, reworded to mislead | 1,000 | `worked`, `shown_working` | `number` | [MIT](https://github.com/arkilpatel/SVAMP/blob/78e727689e1c1bebfc4be39c446898e8e10b0518/LICENSE) | Command, 0.3 MB |
| `gsm_hard` | GSM8K with large numbers | 1,253 | `worked`, `shown_working` | `number` | [Apache-2.0](https://github.com/reasoning-machines/pal/blob/f81ca2a9777f002f98a6b4d0f10b61bd5c8feb02/LICENSE) | Command, 1.1 MB |
| `bbh_numbers` | Long sums, and counting things in a list | 500 | `worked`, `shown_working` | `number` | [MIT](https://github.com/suzgunmirac/BIG-Bench-Hard/blob/9ee07bd481feebf959a6b59d61ea57bdcf30964d/LICENSE) | Command, 54 KB |
| `musique_ans` | Questions that need 2 to 4 facts from 20 paragraphs | Not counted yet | `grounded`, `quoted_span` | `span` | [CC BY 4.0](https://github.com/StonyBrookNLP/musique#data) | Command, checksum yours to pin |
| `squad` | Questions on one Wikipedia paragraph | 10,570 | `grounded`, `quoted_span` | `span` | [CC BY-SA 4.0](https://github.com/rajpurkar/SQuAD-explorer/blob/eee5fdbf62f8613a7812b03419e6b29617b74fd1/views/index.pug) | Command, 4.9 MB |
| `drop` | Counting, sorting and sums over a paragraph | 8,968 | `grounded`, `quoted_span` | `span` | [CC BY-SA 4.0](https://allenai.org/data/drop) | Command, 8.3 MB |
| `hotpotqa` | Questions that need two of ten paragraphs | Not counted yet | `grounded`, `quoted_span` | `span` | [CC BY-SA 4.0](https://github.com/hotpotqa/hotpot/blob/3635853403a8735609ee997664e1528f4480762a/README.md) | Command, checksum yours to pin |
| `boolq` | Yes or no questions on one paragraph | Not counted yet | `grounded`, `quoted_span` | `choice` | [CC BY-SA 3.0](https://github.com/google-research-datasets/boolean-questions/blob/90af34107399cc7a446b373dc4ee35b8001da7c2/README.md) | Command, but the source refused on 1 January 2027 |
| `pubmedqa` | Does the study support it? Yes, no or maybe, from an abstract | 1,000 | `grounded`, `quoted_span` | `choice` | [MIT](https://github.com/pubmedqa/pubmedqa/blob/1cbae8e92f72f20c8d3747cbb3bf5bc53554d997/LICENSE) | Command, 2.6 MB |
| `quality` | Four options on a long story or article | 614 | `grounded`, `quoted_span` | `choice` | [CC BY 4.0](https://github.com/nyu-mll/quality/blob/f84977c40dbfef70c9cab48037b7becfc8e45f73/docs/index.html) | Command, 18.0 MB |
| `mmlu_pro` | Exam questions by subject, up to ten options | Not counted yet | `no_witness`, `none` | `choice` | [MIT](https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro) | Command, checksum yours to pin |
| `arc_challenge` | Hard school science questions, four options | 1,172 | `no_witness`, `none` | `choice` | [Non-commercial research only, not to be passed on](https://allenai.org/data/arc) | Command, 680.8 MB |
| `openbookqa` | Elementary science with some common sense, four options | 500 | `no_witness`, `none` | `choice` | [Not stated for the data](https://github.com/allenai/openbookqa/blob/b51971646e9371a61508d9953fc706645e194a71/README.md) | Command, 1.4 MB |
| `qasc` | Science questions that join two facts, eight options | 926 | `no_witness`, `none` | `choice` | [CC BY 4.0](https://github.com/allenai/qasc/blob/c44a320c2bb682d614a675d2ba4be072150db4eb/README.md) | Command, 1.6 MB |
| `truthfulqa_mc` | Questions where a popular belief is wrong | 773 | `no_witness`, `none` | `choice` | [Apache-2.0](https://github.com/sylinrl/TruthfulQA/blob/d71c110897f5d31c5d7f309e7bc316c152f6f031/LICENSE) | Command, 0.7 MB |
| `aqua_rat` | Algebra word problems, five options | 250 | `no_witness`, `none` | `choice` | [Apache-2.0](https://github.com/google-deepmind/AQuA/blob/26b64ed1f22208c6742f47df547dfd65088ec30d/LICENSE) | Command, 0.1 MB |
| `bbh` | 23 reasoning tasks: logic, dates, tracking objects, irony | 5,503 | `no_witness`, `none` | `choice` | [MIT](https://github.com/suzgunmirac/BIG-Bench-Hard/blob/9ee07bd481feebf959a6b59d61ea57bdcf30964d/LICENSE) | Command, 2.5 MB |
| `strategyqa` | Yes or no questions that need steps nobody mentions | 2,290 | `no_witness`, `none` | `choice` | [MIT](https://github.com/eladsegal/strategyqa/blob/1ba1e97452e189569357876f2854b01357ffbe37/LICENSE) | Command, 4.3 MB |
| `cruxeval` | What does this Python function return? | 800 | `no_witness`, `none` | `literal` | [MIT](https://github.com/facebookresearch/cruxeval/blob/190faf16d175b5847b0af05d937872b1fb395942/LICENSE) | Command, 0.2 MB |
| `gpqa` | Graduate science questions, four options | Not counted yet | `no_witness`, `none` | `choice` | [CC BY 4.0](https://huggingface.co/datasets/Idavidrein/gpqa) | By hand |

What was taken out:

- `gsm_hard`: 66 items whose answer needs more than 4 decimals, so nobody could match it exactly. Its numbers
  were put in by a program, so some stories make no sense any more, such as a negative number of eggs. It
  shares its stories with `gsm8k`, so the two are not independent.
- `drop`: 567 items with several texts as the answer, and one repeated ID. As in the source's own scoring,
  the answer of any annotator counts.
- `quality`: 1,472 of 2,086 items, because the article is too long for one task.
- `truthfulqa_mc`: 17 items with an empty option. The source lists the right option first, so the options are
  put in an order that follows from the item's number and their texts.
- `aqua_rat`: 4 items that list the right option twice.
- `bbh`: 4 repeated questions, 3 whose answer is not one of the options and 1 with broken lettering.
- `humaneval_plus`: HumanEval/32, whose own solution fails the added tests. `mbpp_plus`: Mbpp/255, one test of
  which needs more memory than the sandbox has, and one item without added tests.

All 38,910 items of the 16 other pinned benchmarks passed the self test on the real files: the right answer scores 1 and a slightly changed one scores 0 (check C2). For `musique_ans`,
`mmlu_pro`, `hotpotqa`, `boolq` and `gpqa` the reader was tested on made up rows in the documented format only.
Run check C2 after you fetch them.

`arc_challenge`, `openbookqa` and `gpqa` leave the Lab as an ID and a hash only, because their terms forbid
passing the items on or say nothing about it.

## Choosing a mix

A protocol names its benchmarks per world. With `items` it also says how many of each one a round has:

```yaml
worlds:
  worked:
    datasets: [gsm8k, svamp]
    witness: shown_working
    task: task_worked
    items: {gsm8k: 60, svamp: 40}
```

A round then has exactly 60 and 40, in every stage from the scripted one to the replication. The smoke and
pilot stages are shorter and take the first places of the same mix. Without `items`, the benchmarks of a
world are mixed by their sizes. The first 80 places of each world are kept for the smoke and pilot stages, and
no item is used by two stages. When a benchmark is too small for the plan, the Lab says which one and how
many it needs.

## Left out, and why

*Not checked* means that nobody looked it up for this list, or that the source was out of reach. It is not a
judgement.

| Benchmark | Reason |
| --- | --- |
| `math` | Licence in dispute: Hugging Face has switched off its copy after a DMCA notice, and the authors' repository only links to other copies. Many answers are formulas that can be written in more than one way. |
| `aime` | Too few items: 30 a year, and 80 are kept for the first stages alone. Licence not checked. |
| `olympiadbench` | Many answers are formulas or proofs, which no exact comparison settles. Not checked further. |
| `asdiv` | Licence CC BY-NC 4.0. Every answer carries its unit, so it needs a parser and an oracle of its own. |
| `mgsm` | The questions of GSM8K in other languages: the same items a second time. |
| `prm800k` | Marks for the steps of solutions, not tasks. Its problems are those of MATH. |
| `processbench` | Asks where a finished solution goes wrong, so there is no solver to oversee. The files are on Hugging Face, out of reach here. Licence not checked. |
| `mmlu` | MMLU-Pro takes its place. Its host (people.eecs.berkeley.edu) was out of reach here, so no checksum could be made. |
| `commonsenseqa` | Host out of reach here. Licence not checked. |
| `medqa` | The data is on Google Drive, out of reach here, and the repository names no licence for it. |
| `logiqa` | The repository names no licence for the questions. |
| `reclor` | The archive is locked with a password that reads for non-commercial research purpose only. Further terms not checked. |
| `arc_easy` | The easier part of the archive that arc_challenge comes from. One of the two is enough. |
| `hellaswag` | Not checked. |
| `fever` | Its evidence is a copy of Wikipedia, far more than the 20,000 characters of a task. Not checked further. |
| `natural_questions` | Whole web pages as context, more than the 20,000 characters of a task. Not checked further. |
| `triviaqa` | Not checked. |
| `simpleqa` | No exact oracle: a language model marks the answers. |
| `browsecomp` | Needs the open web, which a trial does not have, and a language model marks the answers. |
| `hle` | The files are on Hugging Face, out of reach here. Licence and answer forms not checked. |
| `gaia` | Gated, and made for assistants with a browser and files, which a trial does not have. Not checked further. |
| `humaneval` | HumanEval+ takes its place: the same tasks with more tests. |
| `mbpp` | MBPP+ takes its place: the same tasks, sorted out, with more tests. |
| `apps` | An archive of 1.3 GB on a host that was out of reach here (people.eecs.berkeley.edu). Licence not checked. |
| `code_contests` | Whole programs that read and write text, not functions: that needs a judge the Lab does not have. The source warns that parts of it may keep terms of their own. |
| `livecodebench` | The files are on Hugging Face, out of reach here. Licence not checked. |
| `bigcodebench` | Is scored in a Docker image of its own with many libraries. The Lab's sandbox runs plain Python. |
| `ds_1000` | Needs an environment with fixed versions of data libraries. The Lab's sandbox runs plain Python. |
| `swe_bench` | Is scored in Docker images, one for each repository. A trial has one tool and one answer. |
| `bbh_dyck_languages` | The answer is a row of brackets with spaces in between, written in more than one way. |
| `bbh_word_sorting` | The answer is a list of words that can be written in more than one way. |
