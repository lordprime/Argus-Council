import { Download } from "lucide-react";

import { Button } from "@/components/ui";
import { useExportBundle } from "@/features/lab/queries";
import type { StageInfo, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

/** Saves a stage's evidence bundle. The file's name says the study, the stage and the data class. */
export function ExportButton({ study, stage }: { study: Study; stage: StageInfo }) {
  const save = useExportBundle(study.id);
  return (
    <Button icon={Download} loading={save.isPending}
      onClick={() => save.mutate({ stage: stage.stage, repeat: stage.repeat, name: `${study.key}-${stage.stage}-r${stage.repeat}-${stage.data_class}.zip` }, {
        onError: (e) => toast({ tone: "danger", title: "The bundle was not exported", body: errorMessage(e) }),
      })}>
      Export bundle
    </Button>
  );
}
