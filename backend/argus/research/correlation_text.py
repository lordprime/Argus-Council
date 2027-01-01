"""What people read about correlations: what a family is, the tables, the R script. No database and no
arithmetic: it takes the rows as they were stored."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from typing import Any

from argus.research import bundle_text as tex
from argus.research.bundle_text import DATA_CLASS_TEXT, csv_cell

NOT_CAUSE = (
    "A correlation does not show cause: what a condition does is answered by the comparisons between "
    "conditions."
)
# One trial per row: what names it, then every measure.
DATA = "round order_index unit world dataset stratum arm model_key replicate data_class".split()
LIST = (
    "round family registered correction family_size x y method points within split_by split_level conditions "
    "estimate ci_low ci_high p_value p_adjusted n trials df resamples dropped_resamples seed refused "
    "disagreement_of data_class trial_set_hash"
).split()
SEPARATOR = " | "  # between the conditions of one cell


def round_name(stage: str, repeat: int) -> str:
    return f"{stage}/r{repeat}"


def family_text(detail: dict[str, Any], data_class: str) -> str:
    """What a family of correlations is, for whoever reads its numbers. ``detail`` is that of any of its
    rows."""
    d, size = detail, detail["family_size"]
    kind, name = d["family"], d["adjustment"]
    many = f"{size:,} correlation{'s' if size != 1 else ''}"
    if kind == "registered":
        text = f"Registered: named in the protocol before it was frozen. {many}, "
        text += "not corrected, as the protocol says." if name == "none" else f"corrected together ({name})."
    elif kind == "planned":
        text = f"Named in the protocol but not registered: {d['why_not_registered']}. {many}, "
        text += "not corrected." if name == "none" else f"corrected together ({name})."
    else:
        if d["everything"]:
            text = f"Exploratory: all {many} that the data allow were looked at. None was chosen beforehand."
        elif kind == "explore":
            text = f"Exploratory: the protocol lists {many} to look at, outside the registered analysis."
        else:
            text = f"Exploratory: {many}, asked for and not registered in the protocol."
        text += f" Corrected over all of them ({name})."
    least = 1 / (d["resamples"] + 1)
    if name != "none" and least * size > 0.05:
        text += (
            f" With {d['resamples']:,} permutations no p value is below {least:.1g}, so a single strong "
            "correlation among this many cannot stay below 0.05 after the correction."
        )
    if d.get("note"):
        text += f" {d['note']}"
    if d.get("unblinded_early"):
        text += " The stage was opened before it was complete, which is recorded as a deviation."
    if pending := d.get("trials_pending"):
        text += f" {pending:,} trial{'s' if pending != 1 else ''} had not ended when this was computed."
    if data_class == "scripted":
        text += " Scripted data: known behaviour, no language model was run."
    return f"{text} {NOT_CAUSE}"


# ---------------------------------------------------------------- tables
def flat(r: dict[str, Any], where: str) -> dict[str, Any]:
    """One stored correlation as a row of ``correlations.csv``. ``where`` is the round it belongs to; empty
    for one whose points are the rounds."""
    d = r["detail"]
    split = d["split"] or {}
    return {
        **{k: r[k] for k in ("estimate", "ci_low", "ci_high", "p_value", "p_adjusted", "n", "data_class")},
        **{k: d[k] for k in ("family", "registered", "family_size", "x", "y", "method", "points", "within")},
        **{k: d.get(k) for k in ("trials", "df", "resamples", "dropped_resamples", "refused")},
        "round": where,
        "correction": d["adjustment"],
        "split_by": split.get("by"),
        "split_level": split.get("level"),
        "conditions": SEPARATOR.join(d["conditions"]),
        "seed": str(d["seed"]),  # a spreadsheet rounds 19 digits
        "disagreement_of": d["disagreement_of"],
        "trial_set_hash": r["trial_set_hash"],
    }


def table(columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> str:
    lines = [",".join(csv_cell(c) for c in columns)]
    lines += [",".join(csv_cell(row.get(c)) for c in columns) for row in rows]
    return "\n".join(lines) + "\n"


def read_table(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text, newline=""), strict=True))


_METHODS = {
    "pearson": "$r$",
    "spearman": r"$\rho$",
    "phi": r"$\phi$",
    "point_biserial": r"$r_{pb}$",
    "repeated_measures": r"$r_{rm}$",
}


def tex_tables(stage: dict[str, Any], rows: Sequence[dict[str, Any]]) -> dict[str, str]:
    """The correlations the protocol names, as LaTeX. The exploratory ones are in ``correlations.csv``
    only: a printed table of them invites picking the largest."""
    named = [r for r in rows if r["detail"]["family"] in ("registered", "planned")]
    if not named:
        return {}
    d = named[0]["detail"]
    text = f"Correlations between measures. {family_text(d, stage['data_class'])}"
    text = f"{tex.caption(stage, text)} Intervals: {100 * d['level']:.4g}%, bootstrap over whole points."
    body = []
    for r in named:
        d = r["detail"]
        where = "all" if d["split"] is None else d["split"]["level"]
        cells = [tex.tex(d["x_label"]), tex.tex(d["y_label"]), tex.tex(where), _METHODS[d["method"]]]
        numbers = [
            tex.number(r["estimate"]),
            tex.interval(r),
            tex.p_text(r["p_value"]),
            tex.p_text(r["p_adjusted"]),
        ]
        body.append([*cells, *numbers, str(r["n"])])
    if refused := sorted({r["detail"]["refused"] for r in named if r["detail"]["refused"]}):
        text += f" Not computed (--): {' '.join(refused)}"
    head = ["Measure", "Measure", "Within", "", "Estimate", "Interval", "$p$", "Adjusted $p$", "$n$"]
    label = f"tab:{tex.slug(stage['study']['key'])}-{stage['stage']}-r{stage['repeat']}-correlations"
    return {"correlations.tex": tex.table("llllrrrrr", head, body, text, label)}


# ---------------------------------------------------------------- the files of an export
def readme(study: str, what: str, data_class: str, texts: Sequence[str]) -> str:
    lines = [
        f"{study}: correlations, {what}",
        "",
        f"Data class: {DATA_CLASS_TEXT[data_class]}.",
        "",
        "data.csv          one row per finished trial: its item, dataset, condition and every measure",
        "correlations.csv  the stored correlations, with their intervals, p values and corrections",
        "correlations.R    works the correlations out again from data.csv in R",
        "",
        *([f"- {t}" for t in texts] or ["No correlation has been computed yet."]),
        "",
        "n counts items (or datasets, rounds, ...), never trials. An item's value is the mean of its trials:",
        "replicates first, then models, then conditions. An empty cell means there is no value, never 0.",
        "A row with `refused` has no number, and says why. Rounds are listed side by side and never pooled.",
        "The intervals are percentile bootstraps over whole items and the p values are permutation tests, so",
        "R's own (from the t distribution) are close to them and not the same.",
        "",
        NOT_CAUSE,
        "",
    ]
    return "\n".join(lines)


def r_script(data_class: str, data: str, listed: str) -> str:
    """The R script. ``data`` and ``listed`` are the two files it reads, from the folder it is run in."""
    folder = "the bundle's folder" if "/" in data else "the folder of these files"
    text = _R.replace("@CLASS@", DATA_CLASS_TEXT[data_class]).replace("@FOLDER@", folder)
    return text.replace("@DATA@", data).replace("@LIST@", listed).replace("@CAUSE@", NOT_CAUSE)


_R = r"""# The stored correlations worked out again in R, from one row per trial.
#
#   Rscript correlations.R        (run it in @FOLDER@; base R is enough)
#
# It reads @DATA@ and @LIST@, prints R's estimate and p value beside the stored ones,
# and stops with an error where an estimate differs. R's p values come from the t distribution, the stored
# ones from a permutation test: they are close, not equal. With the package rmcorr installed, the
# correlations among the trials of an item are also worked out by it.

cat("Data class: @CLASS@\n")
cat("@CAUSE@\n\n")

load_table <- function(file) {
  d <- read.csv(file, colClasses = "character", na.strings = "", check.names = FALSE, encoding = "UTF-8")
  # Texts that a spreadsheet would run as a formula carry an apostrophe in front.
  for (column in names(d)) d[[column]] <- sub("^'", "", d[[column]])
  d
}
d <- load_table("@DATA@")
listed <- load_table("@LIST@")

d$dataset_or_world <- ifelse(is.na(d$dataset), d$world, d$dataset)
factors <- c(dataset = "dataset_or_world", world = "world", stratum = "stratum",
             model = "model_key", condition = "arm")

measure <- function(part, name) {
  if (name %in% names(part)) return(as.numeric(part[[name]]))
  factor <- sub("=.*$", "", name)
  level <- substring(name, nchar(factor) + 2)
  as.numeric(part[[factors[[factor]]]] == level)
}

# The mean by group, over what there is.
mean_by <- function(value, keys) {
  keep <- !is.na(value)
  if (!any(keep)) return(cbind(keys[0, , drop = FALSE], value = numeric(0)))
  group <- interaction(keys[keep, , drop = FALSE], drop = TRUE, sep = "\r")
  first <- !duplicated(group)
  out <- keys[keep, , drop = FALSE][first, , drop = FALSE]
  out$value <- as.vector(tapply(value[keep], group, mean)[as.character(group[first])])
  out
}

# One value per point: replicates first, then models, then conditions, then items.
points_of <- function(part, name, points, of) {
  level <- if (points == "item") rep("", nrow(part))
           else if (points == "round") part$round
           else part[[factors[[points]]]]
  keys <- data.frame(level = level, unit = part$unit, arm = part$arm, model = part$model_key)
  if (name == "disagreement" && !(name %in% names(part))) {
    v <- measure(part, of)
    keep <- !is.na(v)
    by <- interaction(keys[keep, c("level", "unit")], drop = TRUE, sep = "\r")
    runs <- tapply(v[keep], by, length)
    spread <- 1 - abs(2 * tapply(v[keep], by, mean) - 1)
    first <- !duplicated(by)
    out <- keys[keep, c("level", "unit")][first, ]
    out$value <- as.vector(spread[as.character(by[first])])
    out <- out[as.vector(runs[as.character(by[first])]) > 1, ]
  } else {
    out <- mean_by(measure(part, name), keys)
    out <- mean_by(out$value, out[, c("level", "unit", "arm")])
    out <- mean_by(out$value, out[, c("level", "unit")])
  }
  if (points == "item") return(setNames(signif(out$value, 12), out$unit))
  out <- mean_by(out$value, out[, "level", drop = FALSE])
  setNames(signif(out$value, 12), out$level)
}

different <- 0
for (i in seq_len(nrow(listed))) {
  r <- as.list(listed[i, ])
  what <- paste0(r$x, " ~ ", r$y,
                 if (is.na(r$split_by)) "" else paste0(" [", r$split_by, "=", r$split_level, "]"),
                 if (is.na(r$round)) "" else paste0(" ", r$round))
  if (!is.na(r$refused)) {
    cat(what, "| not computed:", r$refused, "\n")
    next
  }
  part <- d[d$data_class == r$data_class & d$arm %in% strsplit(r$conditions, "@BAR@", fixed = TRUE)[[1]], ]
  if (!is.na(r$round)) part <- part[part$round == r$round, ]
  if (!is.na(r$split_by)) part <- part[part[[factors[[r$split_by]]]] == r$split_level, ]
  if (r$within == "true") {
    x <- measure(part, r$x); y <- measure(part, r$y)
    keep <- !is.na(x) & !is.na(y)
    x <- x[keep]; y <- y[keep]; unit <- part$unit[keep]
    keep <- ave(x, unit, FUN = length) > 1
    x <- x[keep]; y <- y[keep]; unit <- unit[keep]
    cx <- x - ave(x, unit); cy <- y - ave(y, unit)
    estimate <- sum(cx * cy) / sqrt(sum(cx^2) * sum(cy^2))
    df <- length(x) - length(unique(unit)) - 1
    p <- 2 * pt(-abs(estimate) * sqrt(df / (1 - estimate^2)), df)
    if (requireNamespace("rmcorr", quietly = TRUE)) {
      fit <- rmcorr::rmcorr("unit", "x", "y", data.frame(unit = factor(unit), x = x, y = y))
      cat("  rmcorr:", format(fit$r, digits = 6), "p", format(fit$p, digits = 3), "\n")
    }
  } else {
    x <- points_of(part, r$x, r$points, r$disagreement_of)
    y <- points_of(part, r$y, r$points, r$disagreement_of)
    both <- intersect(names(x)[!is.na(x)], names(y)[!is.na(y)])
    kind <- if (r$method == "spearman") "spearman" else "pearson"
    test <- if (kind == "spearman") cor.test(x[both], y[both], method = kind, exact = FALSE)
            else cor.test(x[both], y[both], method = kind)
    estimate <- unname(test$estimate); p <- test$p.value
  }
  ok <- isTRUE(abs(estimate - as.numeric(r$estimate)) < 1e-6)
  if (!ok) different <- different + 1
  cat(what, "|", r$method, "|", if (r$registered == "true") "registered" else "exploratory", "| n", r$n,
      "| R", format(estimate, digits = 6), "stored", format(as.numeric(r$estimate), digits = 6),
      "| p in R", format(p, digits = 3), "stored", format(as.numeric(r$p_value), digits = 3),
      "corrected", format(as.numeric(r$p_adjusted), digits = 3), if (ok) "" else "DIFFERENT", "\n")
}
cat("\n", nrow(listed), " correlations, ", different, " different\n", sep = "")
if (different > 0) quit(status = 1)
""".replace("@BAR@", SEPARATOR)
