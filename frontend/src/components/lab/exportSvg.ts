// A chart as a standalone SVG file. The page draws with theme tokens and utility classes, which mean
// nothing outside the app, so both are written out as plain values. The data class goes into the
// drawing itself: a picture that leaves the page still says what kind of data it shows.

import { DATA_CLASS, wrapLabel } from "@/features/lab/logic";
import type { DataClass } from "@/features/lab/types";

const NS = "http://www.w3.org/2000/svg";
const PAD = 16;
const LINE = 15;
/** Average width of a character at 11px, a little on the wide side so that no line runs off the picture. */
const CHAR = 5.9;
const FONT = "Inter, system-ui, sans-serif";
/** The light theme's values, for a token the page does not define. */
const FALLBACK: Record<string, string> = {
  "--surface": "255 255 255", "--text": "28 24 19", "--text-muted": "90 82 70", "--text-subtle": "115 106 91",
  "--info": "31 92 120", "--info-subtle": "225 237 241", "--accent": "122 32 72", "--accent-subtle": "248 235 238",
  "--neutral": "90 82 70", "--neutral-subtle": "241 237 228", "--corr-pos": "92 160 226", "--corr-neg": "236 146 82",
  "--group-1": "37 125 224", "--group-2": "244 114 48", "--group-3": "0 184 148",
};

const token = (name: string) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || FALLBACK[name] || "120 120 120";
const css = (name: string) => `rgb(${token(name).split(/\s+/).join(", ")})`;

/** rgb(var(--x) / a) to a colour every SVG reader understands. */
function plainColours(style: string) {
  return style.replace(/rgb\(\s*var\((--[\w-]+)\)\s*(?:\/\s*([\d.]+)\s*)?\)/g, (_m, name: string, alpha?: string) => {
    const [r, g, b] = token(name).split(/\s+/);
    return alpha ? `rgba(${r}, ${g}, ${b}, ${alpha})` : `rgb(${r}, ${g}, ${b})`;
  });
}

const SIZES: [RegExp, string][] = [[/\btext-2xs\b/, "11px"], [/\btext-xs\b/, "12px"], [/\btext-sm\b/, "13px"]];

function plain(el: Element) {
  const cls = el.getAttribute("class") ?? "";
  const style = plainColours(el.getAttribute("style") ?? "").split(";").map((s) => s.trim()).filter(Boolean);
  const size = SIZES.find(([re]) => re.test(cls));
  if (size) style.push(`font-size: ${size[1]}`);
  if (/\bfont-semibold\b/.test(cls)) style.push("font-weight: 600");
  if (style.length) el.setAttribute("style", style.join("; "));
  el.removeAttribute("class");
  for (const child of [...el.children]) plain(child);
}

function text(x: number, y: number, body: string, size: number, fill: string, weight = 400) {
  const t = document.createElementNS(NS, "text");
  t.setAttribute("x", String(x));
  t.setAttribute("y", String(y));
  t.setAttribute("style", `font-size: ${size}px; font-weight: ${weight}; fill: ${fill}`);
  t.textContent = body;
  return t;
}

export interface ExportMeta { title: string; dataClass: DataClass; /** One line on where the numbers come from. */ source: string }

/** The chart with its title, its data class and its source, as an SVG document. */
export function chartSvg(chart: SVGSVGElement, meta: ExportMeta): string {
  const w = Number(chart.getAttribute("width")) || 560;
  const h = Number(chart.getAttribute("height")) || 240;
  const W = w + PAD * 2;
  const fit = (s: string, width = w) => wrapLabel(s, Math.max(12, Math.floor(width / CHAR)));
  const tone = meta.dataClass === "scripted" ? "--info" : meta.dataClass === "pilot" ? "--neutral" : "--accent";
  const label = `${DATA_CLASS[meta.dataClass].label} data`;
  const chipW = label.length * 5.8 + 14;
  // The title, the note beside the badge and the source all wrap: a phone's picture is narrow.
  const titleLines = wrapLabel(meta.title, Math.floor(w / 7.6));
  const chipY = 14 + titleLines.length * 18;
  const beside = fit(DATA_CLASS[meta.dataClass].gloss, w - chipW - 8);
  const note = beside.length === 1 ? beside : fit(DATA_CLASS[meta.dataClass].gloss);
  const head = chipY + 32 + (beside.length === 1 ? 0 : note.length * LINE);
  const source = fit(meta.source);
  const H = head + h + 12 + source.length * LINE + 4;

  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("width", String(W));
  svg.setAttribute("height", String(H));
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("style", `font-family: ${FONT}`);
  const title = document.createElementNS(NS, "title");
  title.textContent = `${meta.title}. ${label}.`;
  const bg = document.createElementNS(NS, "rect");
  bg.setAttribute("width", String(W));
  bg.setAttribute("height", String(H));
  bg.setAttribute("fill", css("--surface"));

  const badge = document.createElementNS(NS, "g");
  badge.setAttribute("data-class", meta.dataClass);
  const chip = document.createElementNS(NS, "rect");
  for (const [k, v] of Object.entries({ x: PAD, y: chipY, width: chipW, height: 20, rx: 3, fill: css(`${tone}-subtle`) })) chip.setAttribute(k, String(v));
  badge.append(chip, text(PAD + 7, chipY + 14, label, 11, css(tone), 600), ...note.map((l, i) =>
    (beside.length === 1 ? text(PAD + chipW + 8, chipY + 14, l, 11, css("--text-muted")) : text(PAD, chipY + 34 + i * LINE, l, 11, css("--text-muted")))));

  const body = document.createElementNS(NS, "g");
  body.setAttribute("transform", `translate(${PAD} ${head})`);
  const copy = chart.cloneNode(true) as SVGSVGElement;
  for (const el of copy.querySelectorAll("[data-page-only]")) el.remove(); // what is picked on the page is no part of the figure
  for (const child of [...copy.children]) {
    plain(child);
    body.append(child);
  }
  svg.append(title, bg, ...titleLines.map((l, i) => text(PAD, 24 + i * 18, l, 14, css("--text"), 600)), badge, body,
    ...source.map((l, i) => text(PAD, head + h + 20 + i * LINE, l, 11, css("--text-subtle"))));
  return new XMLSerializer().serializeToString(svg);
}

/** "argus-lab-chance-of-a-false-finding-scripted.svg": the class is in the file's name as well. */
export const chartFileName = (meta: ExportMeta) =>
  `argus-lab-${meta.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60)}-${meta.dataClass}.svg`;
