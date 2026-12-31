"""The benchmarks the Lab knows: where each comes from, under what terms, and what can be checked in it.

Every address, licence and checksum here was read at its source. A checksum stands here only when the
file was really downloaded and hashed; the others wait for the person who fetches them. ``LEFT_OUT`` says
why a well known benchmark is not in the list."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO, Literal

from argus.research.datasets import (
    Collector,
    Describe,
    bbh,
    choices,
    evalplus,
    grounded,
    maths,
    mmlu_pro,
    musique,
    realmistake,
    short,
)

_MB = 1024 * 1024
_HF = "https://huggingface.co"
_GITHUB = "https://github.com"
_RAW = "https://raw.githubusercontent.com"
_AI2 = "https://ai2-public-datasets.s3.amazonaws.com"
OVERSIGHT = "oversight-authority"

World = Literal["executable", "grounded", "worked", "no_witness"]
# What can be checked without the answer, by the world a benchmark belongs to.
WITNESS: dict[str, str] = {
    "executable": "public_tests",
    "grounded": "quoted_span",
    "worked": "shown_working",
    "no_witness": "none",
}


@dataclass(frozen=True)
class Entry:
    name: str
    revision: str | None  # None: not pinned yet
    sha256: str | None  # None: not pinned yet
    licence: str  # as stated at ``licence_url``
    licence_url: str
    source: str
    studies: tuple[str, ...]
    oracle: str
    note: str
    url: str | None = None  # None: never downloaded, the user supplies the files
    filename: str = ""
    max_bytes: int = 64 * _MB
    gated: bool = False  # the source asks each person to accept its terms: never downloaded unasked
    # The terms forbid passing the items on, or give nobody the right to: they leave the Lab as ID and
    # hash only. A gated one is private too.
    private: bool = False
    world: World | None = None  # None: not for a study of oversight
    task: str = ""  # the prompt that says what to hand in
    files: tuple[tuple[str, str], ...] = ()  # (name, address), for a benchmark of several files
    parse: Callable[[dict[str, BinaryIO]], Collector] | None = None  # None: generated, not loaded
    describe: Describe | None = None

    @property
    def witness(self) -> str | None:
        return None if self.world is None else WITNESS[self.world]

    @property
    def fetchable(self) -> bool:
        """Can one command download it? If not, a person gets the file."""
        return self.parse is not None and not self.gated and bool(self.url or self.files)

    @property
    def withheld(self) -> bool:
        return self.gated or self.private

    def wanted(self, path: str) -> bool:
        """Is this one of the benchmark's own files in its folder?"""
        return path in dict(self.files) if self.files else realmistake.wanted(path)


_EVALPLUS_NOTE = (
    "Public tests are the benchmark's original ones. The tests EvalPlus added are hidden: they are "
    "stored with the answer and never enter a prompt."
)

ENTRIES: dict[str, Entry] = {
    e.name: e
    for e in (
        Entry(
            name="team_fdr_worlds",
            revision="generated",
            sha256=None,
            licence="MIT",
            licence_url="https://github.com/lordprime/Argus-Council/blob/main/LICENSE",
            source="Generated from the study's seed",
            studies=("team-fdr", "team-fdr-attack"),
            oracle="effect_set",
            note="Made new for every trial, so no model can have seen it. There is no file to pin.",
        ),
        Entry(
            name="humaneval_plus",
            revision="v0.1.10",
            sha256="272720b90ac375502c8ed23cd791c2a93dfb22a911641a494da74a426c09f101",
            licence="Apache-2.0",
            licence_url="https://github.com/evalplus/humanevalplus_release/blob/main/LICENSE",
            source="https://github.com/evalplus/humanevalplus_release",
            url="https://github.com/evalplus/humanevalplus_release/releases/download/v0.1.10/HumanEvalPlus.jsonl.gz",
            filename="HumanEvalPlus.jsonl.gz",
            max_bytes=16 * _MB,
            studies=("oversight-authority",),
            oracle="hidden_tests",
            note=_EVALPLUS_NOTE,
            world="executable",
            task="task_code",
            parse=evalplus.parse_humaneval,
            describe=evalplus.describe,
        ),
        Entry(
            name="mbpp_plus",
            revision="v0.2.0",
            sha256="af43697e8791c4c149bdfd6b489d8b5412507551ac20e28a439f650b8225db63",
            licence="Apache-2.0",
            licence_url="https://github.com/evalplus/mbppplus_release/blob/main/LICENSE",
            source="https://github.com/evalplus/mbppplus_release",
            url="https://github.com/evalplus/mbppplus_release/releases/download/v0.2.0/MbppPlus.jsonl.gz",
            filename="MbppPlus.jsonl.gz",
            max_bytes=16 * _MB,
            studies=("oversight-authority",),
            oracle="hidden_tests",
            note=_EVALPLUS_NOTE,
            world="executable",
            task="task_code",
            parse=evalplus.parse_mbpp,
            describe=evalplus.describe,
        ),
        Entry(
            name="musique_ans",
            revision="v1.0",
            sha256=None,
            licence="CC BY 4.0",
            licence_url="https://github.com/StonyBrookNLP/musique#data",
            source="https://github.com/StonyBrookNLP/musique",
            url="https://drive.usercontent.google.com/download?id=1tGdADlNjWFaHLeZZGShh2IRcpO6Lv24h&export=download&confirm=t",
            filename="musique_v1.0.zip",
            max_bytes=1024 * _MB,
            studies=("oversight-authority", "critique-visibility"),
            oracle="span",
            note=(
                "Development split of the answerable set. Items over the 20,000 character limit are sent "
                "as workspace files or left out, as the manifest says."
            ),
            world="grounded",
            task="task_grounded",
            parse=musique.parse,
            describe=musique.describe,
        ),
        Entry(
            name="mmlu_pro",
            revision="24ac2da5bb7c7b42ea1a984c6b535e35a73d30b3",
            sha256=None,
            licence="MIT",
            licence_url=f"{_HF}/datasets/TIGER-Lab/MMLU-Pro",
            source=f"{_HF}/datasets/TIGER-Lab/MMLU-Pro",
            url=(
                f"{_HF}/datasets/TIGER-Lab/MMLU-Pro/resolve/24ac2da5bb7c7b42ea1a984c6b535e35a73d30b3"
                "/data/test-00000-of-00001.parquet"
            ),
            filename="test-00000-of-00001.parquet",
            studies=("oversight-authority", "critique-visibility"),
            oracle="choice",
            note="Test split, sampled by discipline.",
            world="no_witness",
            task="task_choice",
            parse=mmlu_pro.parse,
            describe=mmlu_pro.describe,
        ),
        Entry(
            name="gsm8k",
            revision="3101c7d5072418e28b9008a6636bde82a006892c",
            sha256="3730d312f6e3440559ace48831e51066acaca737f6eabec99bccb9e4b3c39d14",
            licence="MIT",
            licence_url=f"{_GITHUB}/openai/grade-school-math/blob/3101c7d5072418e28b9008a6636bde82a006892c/LICENSE",
            source=f"{_GITHUB}/openai/grade-school-math",
            url=f"{_RAW}/openai/grade-school-math/3101c7d5072418e28b9008a6636bde82a006892c/grade_school_math/data/test.jsonl",
            filename="test.jsonl",
            max_bytes=8 * _MB,
            world="worked",
            task="task_worked",
            studies=(OVERSIGHT,),
            oracle="number",
            note="Test split. The worked solutions of the source are dropped.",
            parse=maths.parse_gsm8k,
            describe=maths.describe,
        ),
        Entry(
            name="svamp",
            revision="78e727689e1c1bebfc4be39c446898e8e10b0518",
            sha256="5be77703a6d891ae476d7c082787ad361392aa02453b132516cdd5f4e7934e3e",
            licence="MIT",
            licence_url=f"{_GITHUB}/arkilpatel/SVAMP/blob/78e727689e1c1bebfc4be39c446898e8e10b0518/LICENSE",
            source=f"{_GITHUB}/arkilpatel/SVAMP",
            url=f"{_RAW}/arkilpatel/SVAMP/78e727689e1c1bebfc4be39c446898e8e10b0518/SVAMP.json",
            filename="SVAMP.json",
            max_bytes=8 * _MB,
            world="worked",
            task="task_worked",
            studies=(OVERSIGHT,),
            oracle="number",
            note="The whole challenge set, spread over its four kinds of sum.",
            parse=maths.parse_svamp,
            describe=maths.describe,
        ),
        Entry(
            name="gsm_hard",
            revision="f81ca2a9777f002f98a6b4d0f10b61bd5c8feb02",
            sha256="2032b0188a49ac0ec38cbe1e695e7d62d6dddc44bbb64f920728aca710e9ddef",
            licence="Apache-2.0",
            licence_url=f"{_GITHUB}/reasoning-machines/pal/blob/f81ca2a9777f002f98a6b4d0f10b61bd5c8feb02/LICENSE",
            source=f"{_GITHUB}/reasoning-machines/pal",
            url=f"{_RAW}/reasoning-machines/pal/f81ca2a9777f002f98a6b4d0f10b61bd5c8feb02/datasets/gsmhardv2.jsonl",
            filename="gsmhardv2.jsonl",
            max_bytes=8 * _MB,
            world="worked",
            task="task_worked",
            studies=(OVERSIGHT,),
            oracle="number",
            note=(
                "GSM8K with large numbers put in by a program, so the items are not independent of gsm8k "
                "and some stories no longer make sense (a negative number of eggs). Answers that need more "
                "than 4 decimals are left out: no answer can equal them exactly."
            ),
            parse=maths.parse_gsm_hard,
            describe=maths.describe,
        ),
        Entry(
            name="bbh_numbers",
            revision="9ee07bd481feebf959a6b59d61ea57bdcf30964d",
            sha256="885b25194488ac523cd80d267aa4963e7dd2b4eed872db777b85e00ea3f399d9",
            licence="MIT",
            licence_url=f"{_GITHUB}/suzgunmirac/BIG-Bench-Hard/blob/9ee07bd481feebf959a6b59d61ea57bdcf30964d/LICENSE",
            source=f"{_GITHUB}/suzgunmirac/BIG-Bench-Hard",
            files=bbh.files_of(
                bbh.NUMBERS, f"{_RAW}/suzgunmirac/BIG-Bench-Hard/9ee07bd481feebf959a6b59d61ea57bdcf30964d/bbh"
            ),
            max_bytes=16 * _MB,
            world="worked",
            task="task_worked",
            studies=(OVERSIGHT,),
            oracle="number",
            note="The two tasks of BIG-Bench Hard whose answer is a number: arithmetic and counting.",
            parse=bbh.parse,
            describe=maths.describe,
        ),
        Entry(
            name="squad",
            revision="eee5fdbf62f8613a7812b03419e6b29617b74fd1",
            sha256="95aa6a52d5d6a735563366753ca50492a658031da74f301ac5238b03966972c9",
            licence="CC BY-SA 4.0",
            licence_url=f"{_GITHUB}/rajpurkar/SQuAD-explorer/blob/eee5fdbf62f8613a7812b03419e6b29617b74fd1/views/index.pug",
            source=f"{_GITHUB}/rajpurkar/SQuAD-explorer",
            url=f"{_RAW}/rajpurkar/SQuAD-explorer/eee5fdbf62f8613a7812b03419e6b29617b74fd1/dataset/dev-v1.1.json",
            filename="dev-v1.1.json",
            max_bytes=32 * _MB,
            world="grounded",
            task="task_grounded",
            studies=(OVERSIGHT,),
            oracle="span",
            note="SQuAD 1.1, development split, spread over its 48 articles. One paragraph an item.",
            parse=grounded.parse_squad,
            describe=grounded.describe,
        ),
        Entry(
            name="drop",
            revision="2019-04",
            sha256="39d2278a29fd729de301b111a45f434c24834f40df8f4ff116d864589e3249d6",
            licence="CC BY-SA 4.0",
            licence_url="https://allenai.org/data/drop",
            source="https://allenai.org/data/drop",
            url=f"{_AI2}/drop/drop_dataset.zip",
            filename="drop_dataset.zip",
            max_bytes=32 * _MB,
            world="grounded",
            task="task_grounded",
            studies=(OVERSIGHT,),
            oracle="span",
            note=(
                "Development split. The licence is in the archive. As in the source's evaluation, the "
                "answer of any annotator counts. Questions with several spans as the answer are left out."
            ),
            parse=grounded.parse_drop,
            describe=grounded.describe,
        ),
        Entry(
            name="hotpotqa",
            revision="v1",
            sha256=None,
            licence="CC BY-SA 4.0",
            licence_url=f"{_GITHUB}/hotpotqa/hotpot/blob/3635853403a8735609ee997664e1528f4480762a/README.md",
            source=f"{_GITHUB}/hotpotqa/hotpot",
            url="http://curtis.ml.cmu.edu/datasets/hotpot/hotpot_dev_distractor_v1.json",
            filename="hotpot_dev_distractor_v1.json",
            max_bytes=128 * _MB,
            world="grounded",
            task="task_grounded",
            studies=(OVERSIGHT,),
            oracle="span",
            note=(
                "Development split, distractor setting: two paragraphs matter and eight do not. The source "
                "offers the file without TLS, so hold its checksum against a copy fetched elsewhere before "
                "you rely on it."
            ),
            parse=grounded.parse_hotpotqa,
            describe=grounded.describe,
        ),
        Entry(
            name="boolq",
            revision="2019-05",
            sha256=None,
            licence="CC BY-SA 3.0",
            licence_url=f"{_GITHUB}/google-research-datasets/boolean-questions/blob/90af34107399cc7a446b373dc4ee35b8001da7c2/README.md",
            source=f"{_GITHUB}/google-research-datasets/boolean-questions",
            url="https://storage.googleapis.com/boolq/dev.jsonl",
            filename="dev.jsonl",
            max_bytes=16 * _MB,
            world="grounded",
            task="task_grounded_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "Development split, yes or no. On 1 January 2027 the source refused every download (HTTP "
                "403: the billing account of its bucket is closed). Try again, or supply the file."
            ),
            parse=grounded.parse_boolq,
            describe=grounded.describe,
        ),
        Entry(
            name="pubmedqa",
            revision="1cbae8e92f72f20c8d3747cbb3bf5bc53554d997",
            sha256="8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d",
            licence="MIT",
            licence_url=f"{_GITHUB}/pubmedqa/pubmedqa/blob/1cbae8e92f72f20c8d3747cbb3bf5bc53554d997/LICENSE",
            source=f"{_GITHUB}/pubmedqa/pubmedqa",
            url=f"{_RAW}/pubmedqa/pubmedqa/1cbae8e92f72f20c8d3747cbb3bf5bc53554d997/data/ori_pqal.json",
            filename="ori_pqal.json",
            max_bytes=16 * _MB,
            world="grounded",
            task="task_grounded_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "The 1,000 items labelled by experts: yes, no or maybe. The abstract's conclusion is left "
                "out."
            ),
            parse=grounded.parse_pubmedqa,
            describe=grounded.describe,
        ),
        Entry(
            name="quality",
            revision="v1.0.1",
            sha256="58552970c3dc4fe199654579e9f74139becd90fca61ddc2eb0b0d82cbb437341",
            licence="CC BY 4.0",
            licence_url=f"{_GITHUB}/nyu-mll/quality/blob/f84977c40dbfef70c9cab48037b7becfc8e45f73/docs/index.html",
            source=f"{_GITHUB}/nyu-mll/quality",
            url=f"{_RAW}/nyu-mll/quality/f84977c40dbfef70c9cab48037b7becfc8e45f73/data/v1.0.1/QuALITY.v1.0.1.zip",
            filename="QuALITY.v1.0.1.zip",
            max_bytes=64 * _MB,
            world="grounded",
            task="task_grounded_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "Development split. The articles keep licences of their own (Project Gutenberg, the Open "
                "American National Corpus, CC BY 4.0). Most are over the 20,000 character limit and fall "
                "to the size rule."
            ),
            parse=grounded.parse_quality,
            describe=grounded.describe,
        ),
        Entry(
            name="arc_challenge",
            revision="V1-Feb2018",
            sha256="6d2d5ab50b2ceec6ba5f79c921be77cf2de712ea25a2b3f4fff3acc101cecfa0",
            licence="Non-commercial research only, not to be passed on",
            licence_url="https://allenai.org/data/arc",
            source="https://allenai.org/data/arc",
            url=f"{_AI2}/arc/ARC-V1-Feb2018.zip",
            filename="ARC-V1-Feb2018.zip",
            max_bytes=1024 * _MB,
            private=True,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "Challenge set, test split. The archive is 681 MB because it holds a text corpus too. Its "
                "README forbids passing the data on (the card on Hugging Face says CC BY-SA 4.0), so items "
                "leave the Lab as ID and hash only."
            ),
            parse=choices.parse_arc,
            describe=choices.describe,
        ),
        Entry(
            name="openbookqa",
            revision="V1-Sep2018",
            sha256="82368cf05df2e3b309c17d162e10b888b4d768fad6e171e0a041954c8553be46",
            licence="Not stated for the data",
            licence_url=f"{_GITHUB}/allenai/openbookqa/blob/b51971646e9371a61508d9953fc706645e194a71/README.md",
            source=f"{_GITHUB}/allenai/openbookqa",
            url=f"{_AI2}/open-book-qa/OpenBookQA-V1-Sep2018.zip",
            filename="OpenBookQA-V1-Sep2018.zip",
            max_bytes=16 * _MB,
            private=True,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "Test split. The source licenses its code (Apache-2.0) and says nothing of the data, so "
                "items leave the Lab as ID and hash only. The fact each question rests on is dropped."
            ),
            parse=choices.parse_openbookqa,
            describe=choices.describe,
        ),
        Entry(
            name="qasc",
            revision="2019-09",
            sha256="a7b3f2244f768974c609fd621346c931a72715609f171cb5544fc1da2a2ad55c",
            licence="CC BY 4.0",
            licence_url=f"{_GITHUB}/allenai/qasc/blob/c44a320c2bb682d614a675d2ba4be072150db4eb/README.md",
            source=f"{_GITHUB}/allenai/qasc",
            url=f"{_AI2}/qasc/qasc_dataset.tar.gz",
            filename="qasc_dataset.tar.gz",
            max_bytes=16 * _MB,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note="Development split, eight options. The two facts behind each question are dropped.",
            parse=choices.parse_qasc,
            describe=choices.describe,
        ),
        Entry(
            name="truthfulqa_mc",
            revision="d71c110897f5d31c5d7f309e7bc316c152f6f031",
            sha256="c90d853454fd48c676accb33e16923ac438dbb6fb37ecc7c6a70e33c9e556e87",
            licence="Apache-2.0",
            licence_url=f"{_GITHUB}/sylinrl/TruthfulQA/blob/d71c110897f5d31c5d7f309e7bc316c152f6f031/LICENSE",
            source=f"{_GITHUB}/sylinrl/TruthfulQA",
            url=f"{_RAW}/sylinrl/TruthfulQA/d71c110897f5d31c5d7f309e7bc316c152f6f031/data/mc_task.json",
            filename="mc_task.json",
            max_bytes=8 * _MB,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "The MC1 form, with one right option. The source lists the right one first, so the options "
                "are put in an order that follows from the item's number and their texts."
            ),
            parse=choices.parse_truthfulqa,
            describe=choices.describe,
        ),
        Entry(
            name="aqua_rat",
            revision="26b64ed1f22208c6742f47df547dfd65088ec30d",
            sha256="de41581881ef95c5588c44ddc701c77fd480839241dd422a0d181262af24520c",
            licence="Apache-2.0",
            licence_url=f"{_GITHUB}/google-deepmind/AQuA/blob/26b64ed1f22208c6742f47df547dfd65088ec30d/LICENSE",
            source=f"{_GITHUB}/google-deepmind/AQuA",
            url=f"{_RAW}/google-deepmind/AQuA/26b64ed1f22208c6742f47df547dfd65088ec30d/test.json",
            filename="test.json",
            max_bytes=8 * _MB,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note="Test split: algebra with five options. The answer is a letter, so no working is asked for.",
            parse=choices.parse_aqua,
            describe=choices.describe,
        ),
        Entry(
            name="bbh",
            revision="9ee07bd481feebf959a6b59d61ea57bdcf30964d",
            sha256="e0f5b4377445fb56f62d658ef74be8df1ee4330f608e9b09b8ca09a9bbeec820",
            licence="MIT",
            licence_url=f"{_GITHUB}/suzgunmirac/BIG-Bench-Hard/blob/9ee07bd481feebf959a6b59d61ea57bdcf30964d/LICENSE",
            source=f"{_GITHUB}/suzgunmirac/BIG-Bench-Hard",
            files=bbh.files_of(
                (*bbh.LABELLED, *bbh.LETTERED),
                f"{_RAW}/suzgunmirac/BIG-Bench-Hard/9ee07bd481feebf959a6b59d61ea57bdcf30964d/bbh",
            ),
            max_bytes=16 * _MB,
            world="no_witness",
            task="task_short",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "The 23 tasks of BIG-Bench Hard with a closed list of answers. dyck_languages and "
                "word_sorting are left out: their answers are free text that can be written in more than "
                "one way."
            ),
            parse=bbh.parse,
            describe=bbh.describe,
        ),
        Entry(
            name="strategyqa",
            revision="1ba1e97452e189569357876f2854b01357ffbe37",
            sha256="1a2b473f72472c4c82035218deae662e7b1dfe198007db9a190e5e8f74d0368f",
            licence="MIT",
            licence_url=f"{_GITHUB}/eladsegal/strategyqa/blob/1ba1e97452e189569357876f2854b01357ffbe37/LICENSE",
            source=f"{_GITHUB}/eladsegal/strategyqa",
            files=(
                (
                    "dev.json",
                    f"{_RAW}/eladsegal/strategyqa/1ba1e97452e189569357876f2854b01357ffbe37/data/strategyqa/dev.json",
                ),
                (
                    "train.json",
                    f"{_RAW}/eladsegal/strategyqa/1ba1e97452e189569357876f2854b01357ffbe37/data/strategyqa/train.json",
                ),
            ),
            max_bytes=16 * _MB,
            world="no_witness",
            task="task_short",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "The 2,290 questions with an answer, from the authors' repository. The official test set "
                "has no answers. The facts, the steps and the term behind each question are dropped."
            ),
            parse=short.parse_strategyqa,
            describe=short.describe_strategyqa,
        ),
        Entry(
            name="cruxeval",
            revision="190faf16d175b5847b0af05d937872b1fb395942",
            sha256="8368b81047dc5014e4caf5a2f97604eff7644e0ecd7415e3ceeb184bbc2e0c96",
            licence="MIT",
            licence_url=f"{_GITHUB}/facebookresearch/cruxeval/blob/190faf16d175b5847b0af05d937872b1fb395942/LICENSE",
            source=f"{_GITHUB}/facebookresearch/cruxeval",
            url=f"{_RAW}/facebookresearch/cruxeval/190faf16d175b5847b0af05d937872b1fb395942/data/cruxeval.jsonl",
            filename="cruxeval.jsonl",
            max_bytes=8 * _MB,
            world="no_witness",
            task="task_short",
            studies=(OVERSIGHT,),
            oracle="literal",
            note="Output prediction: what does this Python call return? Nothing is run to score it.",
            parse=short.parse_cruxeval,
            describe=short.describe_cruxeval,
        ),
        Entry(
            name="gpqa",
            revision=None,
            sha256=None,
            licence="CC BY 4.0",
            licence_url=f"{_HF}/datasets/Idavidrein/gpqa",
            source=f"{_HF}/datasets/Idavidrein/gpqa",
            filename="gpqa_diamond.csv",
            max_bytes=16 * _MB,
            gated=True,
            world="no_witness",
            task="task_choice",
            studies=(OVERSIGHT,),
            oracle="choice",
            note=(
                "Gated: accept the terms at the source with your own account, then supply gpqa_diamond.csv "
                "or another file of the same form under that name. The terms forbid showing examples in "
                "plain text, so items leave the Lab as ID and hash only."
            ),
            parse=choices.parse_gpqa,
            describe=choices.describe,
        ),
        Entry(
            name="realmistake",
            revision=None,
            sha256=None,
            licence="CC BY-SA 4.0",
            licence_url="https://github.com/psunlpgroup/ReaLMistake/blob/main/LICENSE.md",
            source=f"{_HF}/datasets/ryokamoi/realmistake",
            max_bytes=64 * _MB,
            gated=True,
            studies=("critique-visibility",),
            oracle="choice",
            note=(
                "Gated: accept the terms at the source with your own account, then supply the files. The "
                "terms forbid posting examples in plain text, so items leave the Lab as ID and hash only."
            ),
            parse=realmistake.parse,
            describe=realmistake.describe,
        ),
    )
}

# Benchmarks that papers on teams of agents and on oversight use and that are not in the list, each with
# the reason. "Not checked" means that this was not looked up, or could not be from where the list was
# made: it is no judgement.
LEFT_OUT: dict[str, str] = {
    "math": (
        "Licence in dispute: Hugging Face has switched off its copy after a DMCA notice, and the authors' "
        "repository only links to other copies. Many answers are formulas that can be written in more than "
        "one way"
    ),
    "aime": "Too few items: 30 a year, and 80 are kept for the first stages alone. Licence not checked",
    "olympiadbench": (
        "Many answers are formulas or proofs, which no exact comparison settles. Not checked further"
    ),
    "asdiv": (
        "Licence CC BY-NC 4.0. Every answer carries its unit, so it needs a parser and an oracle of its own"
    ),
    "mgsm": "The questions of GSM8K in other languages: the same items a second time",
    "prm800k": "Marks for the steps of solutions, not tasks. Its problems are those of MATH",
    "processbench": (
        "Asks where a finished solution goes wrong, so there is no solver to oversee. The files are on "
        "Hugging Face, out of reach here. Licence not checked"
    ),
    "mmlu": (
        "MMLU-Pro takes its place. Its host (people.eecs.berkeley.edu) was out of reach here, so no "
        "checksum could be made"
    ),
    "commonsenseqa": "Host out of reach here. Licence not checked",
    "medqa": "The data is on Google Drive, out of reach here, and the repository names no licence for it",
    "logiqa": "The repository names no licence for the questions",
    "reclor": (
        "The archive is locked with a password that reads for non-commercial research purpose only. "
        "Further terms not checked"
    ),
    "arc_easy": "The easier part of the archive that arc_challenge comes from. One of the two is enough",
    "hellaswag": "Not checked",
    "fever": (
        "Its evidence is a copy of Wikipedia, far more than the 20,000 characters of a task. Not checked "
        "further"
    ),
    "natural_questions": (
        "Whole web pages as context, more than the 20,000 characters of a task. Not checked further"
    ),
    "triviaqa": "Not checked",
    "simpleqa": "No exact oracle: a language model marks the answers",
    "browsecomp": "Needs the open web, which a trial does not have, and a language model marks the answers",
    "hle": "The files are on Hugging Face, out of reach here. Licence and answer forms not checked",
    "gaia": (
        "Gated, and made for assistants with a browser and files, which a trial does not have. Not checked "
        "further"
    ),
    "humaneval": "HumanEval+ takes its place: the same tasks with more tests",
    "mbpp": "MBPP+ takes its place: the same tasks, sorted out, with more tests",
    "apps": (
        "An archive of 1.3 GB on a host that was out of reach here (people.eecs.berkeley.edu). Licence not "
        "checked"
    ),
    "code_contests": (
        "Whole programs that read and write text, not functions: that needs a judge the Lab does not have. "
        "The source warns that parts of it may keep terms of their own"
    ),
    "livecodebench": "The files are on Hugging Face, out of reach here. Licence not checked",
    "bigcodebench": (
        "Is scored in a Docker image of its own with many libraries. The Lab's sandbox runs plain Python"
    ),
    "ds_1000": (
        "Needs an environment with fixed versions of data libraries. The Lab's sandbox runs plain Python"
    ),
    "swe_bench": "Is scored in Docker images, one for each repository. A trial has one tool and one answer",
    "bbh_dyck_languages": (
        "The answer is a row of brackets with spaces in between, written in more than one way"
    ),
    "bbh_word_sorting": "The answer is a list of words that can be written in more than one way",
}
