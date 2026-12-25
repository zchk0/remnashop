import { MessagesSquare } from "lucide-react";
import { useTranslation } from "react-i18next";

import { listNotificationChats, NOTIFICATION_GROUPS } from "@entities/notifications/api";
import type { NotificationChat, NotificationGroup } from "@entities/notifications/api";
import { usePermissions } from "@entities/user/use-current-user";
import { NotificationChatRow } from "@features/notification-chats/NotificationChatRow";
import { useAsyncResource } from "@shared/lib/use-async-resource";
import { ErrorState } from "@shared/ui/glass/EmptyState";
import { Section, SectionRows } from "@shared/ui/glass/Section";
import { Spinner } from "@shared/ui/Spinner";

/** One entry per chat and topic, however many groups post there. */
function otherChats(items: NotificationChat[], group: NotificationGroup): NotificationChat[] {
  const byPlace = new Map<string, NotificationChat>();
  for (const chat of items) {
    if (chat.group !== group) byPlace.set(`${chat.chat_id}:${chat.topic_id}`, chat);
  }
  return [...byPlace.values()];
}

/** Which Telegram chat the shop posts each notification group to. */
export function NotificationChatsForm() {
  const { t } = useTranslation();
  const canManage = usePermissions().includes("NOTIFICATION_SETTINGS_MANAGE");
  const [state, , setData] = useAsyncResource(listNotificationChats);

  const change = (group: NotificationGroup, chat: NotificationChat | null) =>
    setData((current) => {
      const items = current.items.filter((item) => item.group !== group);
      if (chat) items.push(chat);
      return { ...current, items, total: items.length };
    });

  return (
    <Section
      icon={MessagesSquare}
      title={t("settings.notificationChats.title")}
      description={t("settings.notificationChats.description")}
    >
      {state.kind === "loading" && <Spinner size="card" />}
      {state.kind === "error" && <ErrorState text={t("common.loadError")} />}
      {state.kind === "ready" && (
        <>
          <p className="mt-4 px-3.5 text-xs text-muted-foreground">{t("settings.notificationChats.guide")}</p>
          <SectionRows divided>
            {NOTIFICATION_GROUPS.filter((group) => state.data.event_types[group]).map((group) => (
              <NotificationChatRow
                key={group}
                group={group}
                eventTypes={state.data.event_types[group]}
                saved={state.data.items.find((item) => item.group === group)}
                known={otherChats(state.data.items, group)}
                canManage={canManage}
                onChange={change}
              />
            ))}
          </SectionRows>
        </>
      )}
    </Section>
  );
}
