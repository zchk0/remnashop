import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { namedEventTypes } from "@entities/notifications/groups";

/** A group's event types in its row's fold-out, one per line; the switches line up with the row's own. */
export function EventTypeRows({
  eventTypes,
  flush = false,
  children,
}: {
  eventTypes: readonly string[];
  /** names from the fold-out's edge, in line with its fields */
  flush?: boolean;
  children: (eventType: string) => ReactNode;
}) {
  const { t, i18n } = useTranslation();
  return (
    // the fold-out is 14px in: the names start under the row's label, the switches end 16px from the edge
    <div className={`flex flex-col pr-0.5 ${flush ? "" : "md:pl-11"}`}>
      {namedEventTypes(eventTypes, t, i18n.language).map(({ type, name }) => (
        <div key={type} className="flex min-h-10 items-center gap-3 py-1">
          <span className="min-w-0 flex-1 text-sm text-foreground/90">{name}</span>
          <div className="flex shrink-0 items-center gap-2">{children(type)}</div>
        </div>
      ))}
    </div>
  );
}
