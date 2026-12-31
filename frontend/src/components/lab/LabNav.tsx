import { useLocation, useNavigate } from "react-router";

import { SectionNav, SelectField, type SectionLink } from "@/components/ui";
import { BREAKPOINT, useMediaQuery } from "@/lib/useMediaQuery";

/** Section tabs, or a select on phones, where four of them would scroll out of sight. */
export function LabNav({ label, links }: { label: string; links: SectionLink[] }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const wide = useMediaQuery(BREAKPOINT.sm);
  if (wide) return <SectionNav label={label} links={links} />;
  return (
    <nav aria-label={label} className="mb-6">
      <SelectField label="Section" value={links.find((l) => l.to === pathname)?.to ?? links[0]!.to} onChange={(e) => void navigate(e.target.value)}>
        {links.map((l) => <option key={l.to} value={l.to}>{l.label}</option>)}
      </SelectField>
    </nav>
  );
}
