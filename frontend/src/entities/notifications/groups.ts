import type { ParseKeys } from "i18next";
import {
  Bell,
  CalendarX,
  ChartColumn,
  CircleAlert,
  Megaphone,
  Server,
  ShieldAlert,
  ShoppingCart,
  Users,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

// Mirrors NOTIFICATION_GROUPS (backend/app/modules/notifications/dto.py); an
// unknown group from the server still renders, just with the fallback icon.
const GROUP_ICONS: Record<string, LucideIcon> = {
  security: ShieldAlert,
  failures: CircleAlert,
  broadcasts: Megaphone,
  money: ShoppingCart,
  infrastructure: Server,
  customers: Users,
  subscriptions: CalendarX,
  reports: ChartColumn,
};

export function notificationGroupIcon(group: string): LucideIcon {
  return GROUP_ICONS[group] ?? Bell;
}

/** A group's event types with their names, in the reader's alphabet. */
export function namedEventTypes(
  eventTypes: readonly string[],
  translate: (key: ParseKeys) => string,
  language: string,
): { type: string; name: string }[] {
  return eventTypes
    .map((type) => ({ type, name: translate(`eventLog.events.${type}` as ParseKeys) }))
    .sort((a, b) => a.name.localeCompare(b.name, language));
}
