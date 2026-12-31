// Live progress of a running stage over the server's event stream. The study query keeps polling as
// well, so a dropped stream only makes the numbers arrive later.

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { auth, refreshOnce, V1 } from "@/lib/api";
import { parseSse } from "@/lib/stream";

import { labKeys } from "./queries";
import type { Series, StageInfo, Study } from "./types";

const MATRIX_EVERY_MS = 3000;

/** `running` names the running stage: when a round ends and the next one starts, the stream is opened again. */
export function useStageProgress(studyId: string, running: string | null) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!running) return;
    const controller = new AbortController();
    let lastMatrix = 0;
    const apply = (info: StageInfo) => {
      qc.setQueryData<Study>(labKeys.study(studyId), (s) => s && {
        ...s, stages: s.stages.map((x) => (x.stage === info.stage && x.repeat === info.repeat ? { ...x, ...info } : x)),
      });
      qc.setQueryData<Series[]>(labKeys.rounds(studyId), (list) => list?.map((r) => ({
        ...r, members: r.members.map((x) => (x.stage === info.stage && x.repeat === info.repeat ? { ...x, ...info } : x)),
      })));
      const over = info.state !== "running";
      if (over || Date.now() - lastMatrix > MATRIX_EVERY_MS) {
        lastMatrix = Date.now();
        void qc.invalidateQueries({ queryKey: over ? labKeys.study(studyId) : [...labKeys.study(studyId), "matrix"] });
      }
    };
    const follow = async () => {
      if (!auth.token) await refreshOnce();
      const resp = await fetch(`${V1}/research/studies/${encodeURIComponent(studyId)}/stream`, {
        headers: { Authorization: `Bearer ${auth.token ?? ""}`, Accept: "text/event-stream" }, signal: controller.signal,
      });
      if (!resp.ok || !resp.body || !resp.headers.get("content-type")?.includes("event-stream")) return;
      for await (const data of parseSse(resp.body)) {
        const info = JSON.parse(data) as StageInfo;
        if (info?.stage) apply(info);
      }
    };
    follow().catch(() => undefined); // polling carries on
    return () => controller.abort();
  }, [qc, studyId, running]);
}
