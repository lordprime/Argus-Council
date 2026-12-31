"""The evidence of several rounds in one zip: every round's own bundle in a folder, unchanged, and beside
them what the rounds show together. ``rounds/verify_rounds.py`` needs only Python. The same data gives
the same bytes."""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.config import Settings, get_settings
from argus.core.errors import ArgusError
from argus.research import bundle, bundle_text, round_summary, rounds, stages
from argus.research.bundle import _HERE, _Limit, _readable, _time, _Zip, csv_cell
from argus.research.bundle_clean import Cleaner
from argus.research.tables import LabResult, LabSeries, LabStage, LabStudy

FORMAT = 1
FOLDER = "rounds"
_COLUMNS = (
    "kind contrast label outcome measure model_key round stage repeat data_class estimate ci_low ci_high n "
    "mean low high sd"
).split()


async def build(
    db: AsyncSession,
    study: LabStudy,
    series: LabSeries,
    out: Path,
    *,
    settings: Settings | None = None,
    max_bytes: int | None = None,
) -> Path:
    """Write the rounds of ``series`` that have started to ``out`` and return its path. Reads the database
    only: a summary that was never computed, or that is out of date, is left out and the README says so.

    A confirmatory round with trials to run is in it as its own bundle is: without outcomes.
    """
    settings = settings or get_settings()
    limit = _Limit(max_bytes or settings.export_max_bytes)
    name = f"{bundle_text.slug(study.key)}-rounds-{series.stage}"
    out = out / f"{name}.zip" if await asyncio.to_thread(out.is_dir) else out
    if not await asyncio.to_thread(out.parent.is_dir):
        raise ArgusError(f"There is no folder {out.parent} to write the bundle to")
    part = out.with_name(f".{out.name}.{uuid.uuid4().hex[:8]}.part")
    rows = await rounds.members(db, series)
    try:
        with tempfile.TemporaryDirectory(prefix="argus-lab-rounds-") as tmp:
            z = _Zip(part, name, limit)
            try:
                for row in rows:
                    one = await bundle.build(
                        db,
                        study,
                        row.stage,
                        Path(tmp) / "round.zip",
                        row.repeat,
                        settings=settings,
                        max_bytes=limit.most,
                        row=row,
                    )
                    await asyncio.to_thread(_copy, one, z, _folder(row))
                await _together(db, study, series, rows, z, Cleaner(settings))
            finally:
                await asyncio.to_thread(z.close)
        await asyncio.to_thread(os.replace, part, out)
    finally:
        await asyncio.to_thread(part.unlink, missing_ok=True)
    return out


def _folder(row: LabStage) -> str:
    return f"round-{row.round_no:02d}-{row.stage}-r{row.repeat}"


def _copy(source: Path, z: _Zip, folder: str) -> None:
    """A round's bundle, byte for byte, under a folder of its own."""
    with zipfile.ZipFile(source) as inner:
        for info in inner.infolist():
            with z.open(f"{folder}/{info.filename.split('/', 1)[1]}") as write, inner.open(info) as f:
                while chunk := f.read(1 << 20):
                    write(chunk)
    source.unlink()


async def _together(
    db: AsyncSession, study: LabStudy, series: LabSeries, rows: list[LabStage], z: _Zip, clean: Cleaner
) -> None:
    view = await round_summary.read(db, series)
    notes = []
    if view["blinded"]:
        notes.append(
            "A confirmatory round has trials to run. Its outcomes, and with them this summary, are closed."
        )
    elif view["computed_at"] is None:
        notes.append("No summary has been computed for these rounds.")
    elif view["stale"]:
        notes.append("The trials changed, or a round ended, after the summary was computed. It is left out.")
    shown = not notes
    stored = await round_summary.stored(db, series) if shown else []
    kept = {(r.kind, r.contrast, r.model_key): r for r in stored}
    contrasts = [
        {**c, "trial_set_hash": kept["rounds", c["contrast"], c["model_key"]].trial_set_hash}
        for c in (view["contrasts"] if shown else [])
    ]
    agreement = [_agreement(a, stored) for a in (view["agreement"] if shown else [])]
    infos = {r.round_no: r for r in rows}
    texts = [bundle_text.DATA_CLASS_TEXT[r.data_class] for r in rows]
    summary: dict[str, Any] = {
        "format": FORMAT,
        "study": study.key,
        "stage": series.stage,
        "rounds_planned": series.rounds,
        "rounds_added": series.added_rounds,
        "state": series.state,
        "note": clean.text(series.note) or None,
        "cap_usd": series.cap_usd,
        "cost_usd": sum(r.spent_usd for r in rows),
        "same_items": view["same_items"],
        "data_classes": list(dict.fromkeys(texts)),
        "computed_at": _time(view["computed_at"]) if shown else None,
        "code_version": stored[0].code_version if stored else None,
        "rounds": [
            {
                "round": number,
                "folder": _folder(r),
                "stage": r.stage,
                "repeat": r.repeat,
                "data_class": r.data_class,
                "state": r.state,
                "units_per_world": r.units,
                "planned": r.planned,
                **(await stages.counts(db, r.id)),
            }
            for number, r in infos.items()
        ],
        "contrasts": contrasts,
        "agreement": agreement,
    }
    said = caption(summary)
    table = [",".join(_COLUMNS)]
    for c in contrasts:
        for one in c["rounds"]:
            table.append(",".join(csv_cell({**c, **one}[column]) for column in _COLUMNS))
    files = {
        "summary.json": _readable({**summary, "caption": said}).encode(),
        "summary.csv": ("\n".join(table) + "\n").encode(),
        "summary.caption.txt": (said + "\n").encode(),
        "rounds.R": _R.replace("@CLASS@", bundle_text._r_string("; ".join(summary["data_classes"]))).encode(),
        "README.txt": readme(summary, said, notes).encode(),
        "verify_rounds.py": (_HERE / "bundle_verify_rounds.py").read_bytes(),
    }
    for name, content in files.items():
        z.text(f"{FOLDER}/{name}", content)
    start = f"{FOLDER}/"
    sums = {name.removeprefix(start): v for name, v in z.sums.items() if name.startswith(start)}
    z.text(f"{FOLDER}/SHA256SUMS", "".join(f"{sums[name]}  {name}\n" for name in sorted(sums)))


def _agreement(view: dict[str, Any], stored: list[LabResult]) -> dict[str, Any]:
    """An agreement with what is needed to work it out from the rounds' tables."""
    names = (view["outcome"], view["condition"], view["model_key"])
    row = next(
        r
        for r in stored
        if r.kind == "agreement" and (r.detail["metric"], r.detail["condition"], r.model_key) == names
    )
    given = ("method", "level", "seed", "resamples", "resamples_undefined", "units_dropped_incomplete")
    return {
        **view,
        "rounds": [
            {**one, "query": query}
            for one, query in zip(row.detail["rounds"], row.query["rounds"], strict=True)
        ],
        "derived": row.detail.get("derived") or {},
        "oracles": row.detail.get("oracles") or {},
        "trial_set_hash": row.trial_set_hash,
        **{k: row.detail.get(k) for k in given},
    }


# ---------------------------------------------------------------- texts
def caption(summary: dict[str, Any]) -> str:
    done = sum(r["state"] == "complete" for r in summary["rounds"])
    named = "; ".join(f"round {r['round']}: {r['stage']} repeat {r['repeat']}" for r in summary["rounds"])
    return " ".join(
        [
            "One row per contrast or rate and round, with the spread between the rounds.",
            f"Study {summary['study']}, {done} complete rounds ({named}).",
            f"Data classes: {'; '.join(summary['data_classes'])}.",
            "The rounds are not added up: mean, low, high and sd describe the estimates of the rounds, "
            "n counts the units of one round, and there is no interval or p value over rounds.",
        ]
    )


def readme(summary: dict[str, Any], said: str, notes: list[str]) -> str:
    lines = [
        f"{summary['study']}: several rounds",
        "",
        "Data classes: " + "; ".join(summary["data_classes"]),
        "",
        said,
        "",
        *(f"READ THIS FIRST: {n}" for n in notes),
        *([""] if notes else []),
        f"{len(summary['rounds'])} rounds started of {summary['rounds_planned']}"
        + (f", {summary['rounds_added']} of them added after the start" if summary["rounds_added"] else "")
        + f". State: {summary['state']}."
        + (f" {summary['note']}" if summary["note"] else ""),
        "",
        "Folders",
        *(
            f"  {r['folder']}/  round {r['round']}, {r['data_class']}, {r['state']}: "
            f"{r['done']} of {r['planned']} trials done, {r['failed']} failed, {r['void']} void"
            for r in summary["rounds"]
        ),
        "  Each is the complete evidence bundle of its round, with a README.md of its own.",
        "",
        "Check it (Python 3.9 or newer, no packages, no network)",
        "  python3 -I rounds/verify_rounds.py",
        "  It runs the verify.py of every round and works out the spread and the agreement again from the",
        "  CSV files of the rounds.",
        "",
        "Files in rounds/",
        "  summary.json      every number of every round, their spread, the agreement between rounds",
        "  summary.csv       the same comparisons as a table, one row per round",
        "  rounds.R          prints and draws them: Rscript rounds/rounds.R",
        "  verify_rounds.py  the check above",
        "",
        "How to read it",
        "  Rounds show how much a result moves when the whole design is run again. N rounds are not one",
        "  sample N times as large. After a confirmatory round the others are replications.",
        "  An empty cell means there is no value. It never means 0.",
        "  Agreement is ICC(2,1): do two rounds give the same result for the same item? Where every round",
        "  makes new items it does not exist, and summary.json says why.",
        "  A text that starts with = + - @ or ' has a ' in front in the CSV, for spreadsheets.",
        "",
    ]
    return "\n".join(lines)


_R = r"""# The rounds of a study side by side, and how far each number moves between them.
#
#   Rscript rounds/rounds.R        (run it in the bundle's folder; needs no package)
#
# It reads rounds/summary.csv, prints every round and the spread, and draws one page per number into
# rounds.pdf. The rounds are never added up into a larger sample.

classes <- @CLASS@
cat("Data classes:", classes, "\n")

d <- read.csv("rounds/summary.csv", colClasses = "character", na.strings = "", encoding = "UTF-8")
if (nrow(d) == 0) {
  cat("There is no summary in this bundle. rounds/README.txt says why.\n")
  quit(status = 0)
}
# Texts that a spreadsheet would run as a formula carry an apostrophe in front.
for (column in names(d)) d[[column]] <- sub("^'", "", d[[column]])
for (column in c("round", "repeat.", "estimate", "ci_low", "ci_high", "n", "mean")) {
  if (column %in% names(d)) d[[column]] <- as.numeric(d[[column]])
}
number <- function(x) ifelse(is.na(x), "-", format(round(x, 4), nsmall = 4, trim = TRUE))

pdf("rounds.pdf", width = 7, height = 5)
key <- paste(d$contrast, d$model_key, sep = " | ")
for (name in unique(key)) {
  part <- d[key == name, ]
  part <- part[order(part$round), ]
  values <- part$estimate[!is.na(part$estimate)]
  cat("\n==", name, "|", part$label[1], "\n")
  for (i in seq_len(nrow(part))) {
    cat(sprintf("  round %d (%s, %s): %s [%s, %s], n = %d\n", as.integer(part$round[i]), part$stage[i],
                part$data_class[i], number(part$estimate[i]), number(part$ci_low[i]),
                number(part$ci_high[i]), as.integer(part$n[i])))
  }
  if (length(values) == 0) {
    cat("  no estimate in any round\n")
    next
  }
  spread <- if (length(values) > 1) sd(values) else NA
  cat("  mean", number(mean(values)), "from", number(min(values)), "to", number(max(values)),
      "| standard deviation between rounds", number(spread), "\n")

  # The spread has to be the one that the export gives.
  stopifnot(abs(mean(values) - part$mean[1]) < 1e-9)
  span <- range(c(part$estimate, part$ci_low, part$ci_high, if (part$measure[1] == "difference") 0),
                na.rm = TRUE)
  if (diff(span) == 0) span <- span + c(-0.5, 0.5)
  plot(part$round, part$estimate, pch = 19, xaxt = "n", ylim = span, xlab = "Round",
       xlim = range(part$round) + c(-0.5, 0.5), ylab = paste(part$measure[1], "of", part$outcome[1]),
       main = name, cex.main = 0.9)
  axis(1, at = part$round)
  bars <- which(!is.na(part$ci_low) & !is.na(part$ci_high))
  segments(part$round[bars], part$ci_low[bars], part$round[bars], part$ci_high[bars])
  abline(h = mean(values), lty = 2)
  if (part$measure[1] == "difference") abline(h = 0, col = "grey60")
  above <- paste(strwrap(paste("Data classes:", classes), 95), collapse = "\n")
  mtext(above, side = 3, line = 0.1, cex = 0.55)
  mtext("Bars: interval of each round. Dashed: mean of the rounds, which are not added up.", side = 1,
        line = 4, cex = 0.6)
}
invisible(dev.off())
cat("\nDrawn: rounds.pdf\n")
"""
