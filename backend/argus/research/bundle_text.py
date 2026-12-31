"""The parts of an evidence bundle that people read: captions, LaTeX tables, the R script, README."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

DATA_CLASS_TEXT = {
    "scripted": "scripted (known behaviour, no language model was run; not a finding about models)",
    "pilot": "pilot (for planning only, never pooled with the main result)",
    "confirmatory": "confirmatory (the registered run)",
    "replication": "replication (fresh units and seeds)",
}
VOID_LIMIT = 0.02  # evidence rule 5


# ---------------------------------------------------------------- CSV
def csv_cell(value: Any) -> str:
    """One cell. A text that a spreadsheet would run as a formula gets an apostrophe in front, and so
    does one that starts with an apostrophe, so ``verify.cell`` can take it off again. Numbers stay
    numbers: a negative one is no formula."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if value[:1] in ("=", "+", "-", "@", "\t", "\r", "\n", "'"):
        value = "'" + value
    if any(c in value for c in ',"\r\n'):
        return '"' + value.replace('"', '""') + '"'
    return str(value)


# ---------------------------------------------------------------- captions
def void_text(stage: dict[str, Any], model: str | None = None) -> str:
    """The void trials of every condition, for one model or for all."""
    cells = [v for v in stage["void"] if model in (None, "all", v["model_key"])]
    many = len({v["model_key"] for v in cells}) > 1
    parts = [
        f"{v['condition']}{' with ' + v['model_key'] if many else ''} {v['void']} of {v['trials']}"
        for v in cells
    ]
    void, total = sum(v["void"] for v in cells), sum(v["trials"] for v in cells)
    out = f"Void trials: {void} of {total}" + (f" ({', '.join(parts)})." if parts else ".")
    if high := [v["condition"] for v in cells if v["void"] > VOID_LIMIT * v["trials"]]:
        out += f" More than 2% are void in {', '.join(dict.fromkeys(high))}."
    return out


def caption(stage: dict[str, Any], what: str, model: str | None = None) -> str:
    """What every table says about itself, whoever cuts it out of its page."""
    out = [
        what,
        f"Study {stage['study']['key']}, stage {stage['stage']}, repeat {stage['repeat']}.",
        f"Data class: {stage['data_class_text']}.",
        void_text(stage, model),
    ]
    if stage["pending"]:
        out.append(f"Incomplete: {stage['pending']} of {stage['planned']} trials have not ended.")
    if stage["blinded"]:
        out.append("Outcomes are closed until every trial has ended.")
    elif stage["unblinded_at"]:
        out.append(f"Results were opened early, on {stage['unblinded_at'][:10]}, recorded as a deviation.")
    if stage["data_class"] == "confirmatory" and not stage["protocol"]["frozen_at"]:
        out.append("The protocol was not frozen.")
    return " ".join(out)


# ---------------------------------------------------------------- LaTeX
_TEX = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "<": r"\textless{}",
    ">": r"\textgreater{}",
    "|": r"\textbar{}",
    '"': r"\textquotedbl{}",
    "\n": " ",
    "\r": " ",
}


def tex(text: str) -> str:
    return "".join(_TEX.get(c, c) for c in text)


def number(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "--"
    text = f"{value:.{digits}f}"
    return f"$-${text[1:]}" if text.startswith("-") and float(text) != 0 else text.lstrip("-")


def p_text(value: float | None) -> str:
    if value is None:
        return "--"
    return "$<$0.001" if value < 0.001 else f"{value:.3f}"


def interval(r: dict[str, Any]) -> str:
    if r["ci_low"] is None:
        return "--"
    return f"[{number(r['ci_low'])}, {number(r['ci_high'])}]"


def table(columns: str, head: Sequence[str], body: Iterable[Sequence[str]], text: str, label: str) -> str:
    lines = [
        "% Needs \\usepackage{booktabs}",
        r"\begin{table}[htbp]",
        r"\centering",
        rf"\caption{{{tex(text)}}}",
        rf"\label{{{label}}}",
        rf"\begin{{tabular}}{{{columns}}}",
        r"\toprule",
        " & ".join(head) + r" \\",
        r"\midrule",
        *(" & ".join(row) + r" \\" for row in body),
        r"\bottomrule",
        r"\end{tabular}",
        r"\end{table}",
    ]
    return "\n".join(lines) + "\n"


_KINDS = {
    "primary": "Primary contrasts, paired by unit.",
    "secondary": "Secondary contrasts, paired by unit.",
    "exploratory": "Exploratory contrasts, not in the protocol; p values are not adjusted.",
    "descriptive": "Outcomes by condition.",
    "by_dataset": "Contrasts in each dataset by itself: a description, with p values that are not adjusted.",
    "heterogeneity": "Does the effect differ between datasets? The standard deviation of their effects.",
    "rates_by_dataset": "Outcomes by condition, in each dataset by itself.",
}


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower() or "x"


def tables(
    stage: dict[str, Any], results: list[dict[str, Any]], more: Mapping[str, str] | None = None
) -> dict[str, str]:
    """File name -> LaTeX: the trials of the stage, and per model the contrasts and the rates, then
    ``more``."""
    prefix = f"tab:{slug(stage['study']['key'])}-{stage['stage']}-r{stage['repeat']}"
    rows = [
        [tex(c["condition"]), tex(c["model_key"]), *(str(c[k]) for k in ("trials", "done", "failed", "void"))]
        for c in stage["void"]
    ]
    head = ["Condition", "Model", "Planned", "Done", "Failed", "Void"]
    text = caption(stage, "Trials by condition. Failed trials are part of the done ones and count.")
    out = {"trials.tex": table("llrrrr", head, rows, text, f"{prefix}-trials")}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in results:
        rate = r["kind"] == "by_dataset" and "test" not in r["detail"]
        groups.setdefault(("rates_by_dataset" if rate else r["kind"], r["model_key"]), []).append(r)
    models = sorted({m for _, m in groups})
    for (kind, model), found in groups.items():
        # The number keeps two models apart whose names become the same file name.
        name = f"{kind.replace('_', '-')}-{models.index(model) + 1}-{slug(model)}"
        who = "all models together" if model == "all" else f"model {model}"
        text = caption(stage, f"{_KINDS[kind]} Results for {who}.", model)
        levels = sorted({f"{100 * r['detail']['level']:.4g}%" for r in found if r["detail"].get("level")})
        text += f" Intervals: {' and '.join(levels)}." if levels else ""
        if kind in ("descriptive", "rates_by_dataset"):
            split = kind == "rates_by_dataset"
            head = ["Outcome", *["Dataset"] * split, "Condition", "Estimate", "Interval", "Units"]
            body = [
                [
                    tex(r["detail"]["outcome"]),
                    *[tex(r["detail"].get("dataset", ""))] * split,
                    tex(r["detail"]["arms"][0]),
                    number(r["estimate"]),
                    interval(r),
                    str(r["n"]),
                ]
                for r in found
            ]
            out[f"{name}.tex"] = table("lllrrr" if split else "llrrr", head, body, text, f"{prefix}-{name}")
            continue
        if adjustment := {r["detail"].get("adjustment") for r in found} - {None, "none"}:
            text += f" Adjusted p: {', '.join(sorted(adjustment))}."  # type: ignore[arg-type]
        head = [
            "Contrast",
            "Comparison",
            "Spread" if kind == "heterogeneity" else "Difference",
            "Interval",
            "$p$",
            "Adjusted $p$",
            "Units",
        ]
        body = [
            [
                tex(r["contrast"]),
                tex(r["label"]),
                number(r["estimate"]),
                interval(r),
                p_text(r["p_value"]),
                p_text(r["p_adjusted"]),
                str(r["n"]),
            ]
            for r in found
        ]
        out[f"{name}.tex"] = table("llrrrrr", head, body, text, f"{prefix}-{name}")
    out |= more or {}
    inputs = "".join(f"\\input{{{name.removesuffix('.tex')}}}\n" for name in out)
    out["preview.tex"] = (
        "% Shows every table: run pdflatex preview.tex in a copy of this folder.\n"
        "\\documentclass{article}\n\\usepackage[T1]{fontenc}\n\\usepackage[utf8]{inputenc}\n"
        "\\usepackage{booktabs}\n\\usepackage[landscape,margin=2cm]{geometry}\n\\begin{document}\n"
        f"{inputs}\\end{{document}}\n"
    )
    return out


# ---------------------------------------------------------------- R
def _r_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def r_script(stage: dict[str, Any], arms: Sequence[str]) -> str:
    levels = ", ".join(_r_string(a) for a in arms)
    return _R.replace("@ARMS@", levels).replace("@CLASS@", _r_string(stage["data_class_text"]))


_R = r"""# Mixed logistic model of the binary outcomes. A sensitivity check only: the registered tests are the
# ones in results.json, and nothing here replaces them.
#
#   Rscript analysis/mixed_model.R        (run it in the bundle's folder; needs the package lme4)
#
# It reads data/outcomes.csv: one row per done trial and outcome, failures scored as the protocol says.

library(lme4)

conditions <- c(@ARMS@)  # the first one is the reference
cat("Data class:", @CLASS@, "\n")
cat("Sensitivity check, not the registered analysis.\n")

d <- read.csv("data/outcomes.csv", colClasses = "character", na.strings = "", encoding = "UTF-8")
# Texts that a spreadsheet would run as a formula carry an apostrophe in front.
for (column in names(d)) d[[column]] <- sub("^'", "", d[[column]])
d$value <- as.numeric(d$value)
d <- d[d$type == "binary" & !is.na(d$value), ]
d$arm <- factor(d$arm, levels = conditions)

fit_one <- function(part) {
  part$arm <- droplevels(part$arm)
  if (nlevels(part$arm) < 2 || length(unique(part$value)) < 2) {
    return("not fitted: the outcome or the condition does not vary")
  }
  # A slope for each unit can be told from noise only where units were run more than once.
  repeated <- any(duplicated(part[, c("unit", "arm")]))
  formula <- if (repeated) value ~ arm + (1 + arm | unit) else value ~ arm + (1 | unit)
  cat("Model:", deparse(formula), "\n")
  tryCatch(
    summary(glmer(formula, data = part, family = binomial,
                  control = glmerControl(optimizer = "bobyqa", optCtrl = list(maxfun = 2e5)))),
    error = function(e) paste("not fitted:", conditionMessage(e))
  )
}

for (outcome in unique(d$outcome)) {
  for (model in unique(d$model_key)) {
    part <- d[d$outcome == outcome & d$model_key == model, ]
    cat("\n==", outcome, "|", model, "|", nrow(part), "trials,", length(unique(part$unit)), "units\n")
    print(fit_one(part))
  }
}
"""


# ---------------------------------------------------------------- README
def readme(stage: dict[str, Any], notes: Sequence[str]) -> str:
    """What this folder is, how to check it, and what a check does not show."""
    p, blinded = stage["protocol"], stage["blinded"]
    frozen = f"frozen on {p['frozen_at'][:10]}" if p["frozen_at"] else "a draft, not frozen"
    counts = stage["counts"]
    lines = [
        f"# {stage['study']['key']}: {stage['stage']}, repeat {stage['repeat']}",
        "",
        f"**Data class: {stage['data_class_text']}.**",
        "",
        f'Evidence for one stage of the study "{stage["study"]["name"]}". '
        f"Protocol version {p['version']}, {frozen}. Code: commit {stage['commit'] or 'unknown'}.",
        "",
        f"{stage['planned']} trials planned: {counts['done']} done, of which {counts['failed']} failed; "
        f"{counts['void']} void; {stage['pending']} not ended.",
        "",
        void_text(stage),
        "",
    ]
    if blinded:
        lines += [
            "**The outcomes of this stage are closed.** Trials are still to run, so there are no scores, "
            "results, prompts, outputs, details of attempts or row hashes here: each of them could tell how "
            "the conditions compare. The head hash covers the trials that have ended so far.",
            "",
        ]
    if notes:
        lines += ["## Read this first", "", *(f"- {n}" for n in notes), ""]
    lines += [
        "## Check it",
        "",
        "    python3 -I verify.py",
        "",
        "It needs Python 3.9 or newer, no packages and no network. It reads this folder and says what holds "
        "and what does not. A single changed byte, an added file and a missing one all fail. (Opening the "
        "folder on a Mac may add `.DS_Store`; that counts as an added file.)",
        "",
        *(
            []
            if blinded
            else [
                "    python3 -I recompute.py",
                "",
                "It works out every number of `results.json` again from the CSV files, random procedures "
                "included. It needs numpy and scipy.",
                "",
            ]
        ),
        "A folder that agrees with itself could still have been rebuilt from scratch. What rules that out is "
        "a hash that was posted elsewhere at the time. Compare these with the posts named in "
        "`protocol/anchors.json`:",
        "",
        f"- protocol: `{p['sha256']}`",
        f"- head hash of this stage: `{stage['head_hash']}`",
        "",
        "`verify.py` is a copy of `backend/argus/research/bundle_verify.py` in the repository. If you do not "
        "trust the sender, take it from there.",
        "",
        "## What is here",
        "",
        "| File | Content |",
        "|---|---|",
        "| `stage.json` | The stage in numbers: trials, void ones, commit, hashes |",
        "| `protocol/` | The manifest (`manifest.canonical.json` is the exact text that was hashed), dated "
        "deviations, anchors, prompt templates |",
        "| `checks.json` | Instrument checks stored for this commit and these settings |",
        "| `data/trials`, `data/attempts` | Every trial, and every try at one, as CSV and Parquet |",
    ]
    if not blinded:
        lines += [
            "| `data/scores` | What the oracle said, blind to the condition |",
            "| `data/outcomes` | The value of each done trial as the analysis uses it |",
            "| `data/measures` | Everything measured about each done trial, one row each |",
            "| `data/prompts.jsonl`, `data/outputs.jsonl` | The exact texts, one per line with its SHA-256 |",
            "| `data/items.jsonl` | Benchmark items the trials used, if any |",
            "| `results.json` | Every result, with the query and the hash of the trials it rests on |",
            "| `tables/` | The results as LaTeX (needs `booktabs`) and CSV |",
            "| `tables/correlations.csv`, `analysis/correlations.R` | Correlations between measures, if any "
            "were computed, and a script that works them out again in R. They do not show cause |",
            "| `analysis/mixed_model.R` | A mixed logistic model, as a sensitivity check only |",
        ]
    lines += [
        "",
        "## Reading the CSV files",
        "",
        "- UTF-8, one header row. The caption of each file is beside it, in `NAME.caption.txt`.",
        "- An empty cell means there is no value. It never means 0.",
        "- A text that starts with `=`, `+`, `-`, `@`, a tab, a line break or `'` has a `'` in front, "
        "so that a spreadsheet does not run it as a formula. `verify.py` and the R script take it off again. "
        "The Parquet files hold the texts as they are.",
        "- Seeds have up to 19 digits. A spreadsheet rounds them, so read them as text.",
        "- `order_index` numbers the trials and joins the tables. Times are UTC.",
        "",
        "## What counts",
        "",
        "- A refusal, an unreadable answer or a spent budget is a failure, and it counts. Only faults of the "
        "infrastructure make a trial void. Void trials are counted, never filled in.",
        "- A row hash covers the trial, all its attempts and the scores it ended with. A score added later "
        "says `false` in `in_row_hash`.",
        "- `[REDACTED]`, `[HOST]`, `[USER]` and `[WITHHELD]` stand for keys, machine names, account names "
        "and items of gated datasets that were taken out before the export. The column `redacted` names the "
        "fields. Hashes are always of the original.",
        "",
    ]
    return "\n".join(lines)
