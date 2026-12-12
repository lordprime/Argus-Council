import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ForestPlot, orderedInterval, ReliabilityDiagram, ScatterPlot, type CalibrationBin } from "@/components/insights/statsCharts";

const row = (over = {}) => ({ label: "A", value: 0.5, lo: 0.3, hi: 0.7, n: 20, ...over });

describe("ForestPlot", () => {
  it("draws a point and whisker per row and reads each row out to keyboard users", async () => {
    const { container } = render(<ForestPlot label="Rates" rows={[row(), row({ label: "B", value: 0.9, lo: 0.8, hi: 0.95 })]} />);
    expect(screen.getByRole("img", { name: "Rates" })).toBeInTheDocument();
    expect(container.querySelectorAll("circle")).toHaveLength(2);
    await userEvent.tab();
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", "A: 50%, interval 30% to 70%, n 20");
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", expect.stringContaining("B: 90%"));
  });

  it("copes with no rows", () => {
    const { container } = render(<ForestPlot label="Empty" rows={[]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(0);
    expect(screen.getByRole("slider")).toHaveAttribute("tabindex", "-1");
  });

  it("puts a reversed interval the right way round and clamps values outside the domain", () => {
    expect(orderedInterval(0.9, 0.1)).toEqual([0.1, 0.9]);
    const { container } = render(<ForestPlot label="Odd" rows={[row({ value: 5, lo: 9, hi: -3 }), row({ label: "C", value: -2, lo: -2, hi: -1 })]} />);
    const xs = [...container.querySelectorAll("circle")].map((c) => Number(c.getAttribute("cx")));
    expect(xs.every((x) => Number.isFinite(x))).toBe(true);
    expect(xs[0]).toBeGreaterThan(xs[1]!);
  });

  it("shows no marker or whisker for NaN, null and infinite values", () => {
    const { container } = render(<ForestPlot label="Bad" reference={Number.NaN}
      rows={[row({ value: Number.NaN, lo: Number.NaN, hi: null }), row({ label: "N", value: null, lo: null, hi: null }), row({ label: "I", value: Number.POSITIVE_INFINITY, lo: 0, hi: Number.POSITIVE_INFINITY })]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(0);
    expect(container.querySelectorAll("g[stroke-width='2'] line")).toHaveLength(0);
    expect(container.innerHTML).not.toContain("NaN");
  });

  it("survives a degenerate or inverted domain and a very long label", () => {
    const { container } = render(<ForestPlot label="Dom" domain={[1, 1]} rows={[row({ label: "x".repeat(400) })]} />);
    expect(container.innerHTML).not.toContain("NaN");
    render(<ForestPlot label="Inv" domain={[5, 0]} rows={[row()]} />);
    expect(screen.getAllByRole("img").length).toBe(2);
  });
});

describe("ScatterPlot", () => {
  it("plots finite points and ignores the rest", () => {
    const { container } = render(<ScatterPlot label="S" xLabel="Cost" yLabel="Quality"
      points={[{ label: "a", x: 1, y: 0.5 }, { label: "b", x: Number.NaN, y: 1 }, { label: "c", x: 2, y: Number.POSITIVE_INFINITY }]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(1);
    expect(container.innerHTML).not.toContain("NaN");
  });

  it("says so when there is nothing to plot", () => {
    render(<ScatterPlot label="S" xLabel="x" yLabel="y" points={[]} />);
    expect(screen.getByText("No points to plot")).toBeInTheDocument();
  });

  it("handles a single point, all-zero data and points outside a fixed domain", () => {
    const { container } = render(<ScatterPlot label="S" xLabel="x" yLabel="y" yDomain={[0, 1]} points={[{ label: "a", x: 0, y: 0 }, { label: "b", x: 0, y: 7 }]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(2);
    expect(container.innerHTML).not.toContain("NaN");
  });

  it("reads a point out with axis labels", async () => {
    render(<ScatterPlot label="S" xLabel="Cost" yLabel="Quality" formatY={(v) => `${v * 100}%`} points={[{ label: "Ana", x: 1, y: 0.5 }]} />);
    await userEvent.tab();
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", "Ana: Cost 1, Quality 50%");
  });
});

describe("ReliabilityDiagram", () => {
  const bin = (over: Partial<CalibrationBin> = {}): CalibrationBin => ({ lo: 0, hi: 0.5, n: 4, mean_p: 0.3, mean_y: 0.25, ...over });

  it("plots one dot per usable bin and the diagonal", () => {
    const { container } = render(<ReliabilityDiagram label="R" bins={[bin(), bin({ lo: 0.5, hi: 1, mean_p: 0.8, mean_y: 0.9, n: 9 })]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(2);
    expect(container.querySelectorAll("line[stroke-dasharray]")).toHaveLength(1);
  });

  it("drops empty bins and bins with missing or non-finite means", () => {
    const { container } = render(<ReliabilityDiagram label="R" bins={[bin({ n: 0 }), bin({ mean_p: null }), bin({ mean_y: Number.NaN }), bin({ n: Number.NaN })]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(0);
    expect(screen.getByText("No points to plot")).toBeInTheDocument();
  });

  it("names a bin even when its edges are missing, and sizes larger bins bigger", () => {
    const { container } = render(<ReliabilityDiagram label="R" bins={[bin({ lo: null, hi: null, n: 1 }), bin({ n: 100, mean_p: 0.9, mean_y: 0.9 })]} />);
    const r = [...container.querySelectorAll("circle")].map((c) => Number(c.getAttribute("r")));
    expect(r[1]).toBeGreaterThan(r[0]!);
  });
});
