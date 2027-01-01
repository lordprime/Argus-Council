// A plain text field with line numbers. The numbers follow the scrolling of the text and mark the lines
// that have a problem; everything else is the browser's own text field, so it works with any keyboard.

import { useId, useImperativeHandle, useRef, useState, type Ref } from "react";

import { cn } from "@/lib/cn";

const LINE_PX = 20;
const PAD_PX = 8;

export interface PlanEditorHandle { goTo: (caret: number, line: number) => void }

export function PlanEditor({ ref, value, onChange, readOnly, problemLines, describedBy }: {
  ref?: Ref<PlanEditorHandle>; value: string; onChange: (text: string) => void; readOnly?: boolean; problemLines: Set<number>; describedBy?: string;
}) {
  const id = useId();
  const box = useRef<HTMLTextAreaElement>(null);
  const [top, setTop] = useState(0);
  const lines = value.split("\n").length;
  const digits = Math.max(2, String(lines).length);
  useImperativeHandle(ref, () => ({
    goTo(caret, line) {
      const el = box.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(caret, caret);
      el.scrollTop = Math.max(0, (line - 4) * LINE_PX);
    },
  }), []);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium">{readOnly ? "Plan as YAML, read only" : "Plan as YAML"}</label>
      <div className={cn("flex h-[28rem] min-w-0 overflow-hidden rounded-md border border-border-strong bg-surface font-mono text-xs", "focus-within:outline-solid focus-within:outline-2 focus-within:outline-offset-1")}>
        <div aria-hidden className="shrink-0 overflow-hidden border-r border-border bg-surface-2 text-right text-fg-subtle tabular select-none">
          <div style={{ transform: `translateY(${PAD_PX - top}px)`, lineHeight: `${LINE_PX}px` }}>
            {Array.from({ length: lines }, (_, i) => (
              <div key={i} data-problem={problemLines.has(i + 1) || undefined} className={cn("pr-2 pl-1", problemLines.has(i + 1) && "bg-danger-subtle font-semibold text-danger")}>
                <span className="inline-block w-2.5 text-left">{problemLines.has(i + 1) ? "!" : ""}</span><span className="inline-block" style={{ minWidth: `${digits}ch` }}>{i + 1}</span>
              </div>
            ))}
          </div>
        </div>
        <textarea ref={box} id={id} value={value} onChange={(e) => onChange(e.target.value)} onScroll={(e) => setTop(e.currentTarget.scrollTop)} readOnly={readOnly} wrap="off"
          spellCheck={false} autoCapitalize="off" autoCorrect="off" autoComplete="off" aria-invalid={problemLines.size > 0 || undefined} aria-describedby={describedBy}
          className="min-w-0 flex-1 resize-none overflow-auto whitespace-pre bg-transparent px-3 text-fg outline-none" style={{ lineHeight: `${LINE_PX}px`, paddingBlock: PAD_PX, tabSize: 2 }} />
      </div>
    </div>
  );
}
