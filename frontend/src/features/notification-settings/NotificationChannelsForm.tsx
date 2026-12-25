import type { ParseKeys } from "i18next";
import { Bell, BellRing, ChevronDown, Send } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { getNotificationChannels, sendTestPush, updateNotificationChannels } from "@entities/notifications/api";
import type { NotificationChannels } from "@entities/notifications/api";
import { EventTypeRows } from "@entities/notifications/EventTypeRows";
import { notificationGroupIcon } from "@entities/notifications/groups";
import { pushApi } from "@entities/notifications/push-api";
import { usePermissions } from "@entities/user/use-current-user";
import { getErrorMessage } from "@shared/api/http";
import { useLoadGateHold } from "@shared/lib/load-gate";
import { currentPushEndpoint, detectPushSupport, disablePush, enablePush } from "@shared/lib/push";
import type { EnablePushResult } from "@shared/lib/push";
import { toast } from "@shared/lib/toast";
import { useAsyncResource } from "@shared/lib/use-async-resource";
import { Button } from "@shared/ui/Button";
import { EYEBROW_CLASS } from "@shared/ui/classes";
import { ErrorState } from "@shared/ui/glass/EmptyState";
import { Row } from "@shared/ui/glass/Row";
import { Section, SectionRows } from "@shared/ui/glass/Section";
import { Switch } from "@shared/ui/glass/Switch";
import { Spinner } from "@shared/ui/Spinner";
import { PushDevicesList } from "@features/notification-settings/PushDevicesList";

const PUSH_ERRORS: Record<Exclude<EnablePushResult, "subscribed">, ParseKeys> = {
  denied: "profile.notifications.push.denied",
  "not-configured": "profile.notifications.push.notConfiguredError",
  failed: "profile.notifications.push.failed",
};

export function NotificationChannelsForm() {
  const { t } = useTranslation();
  const canView = usePermissions().includes("NOTIFICATIONS_VIEW");
  const [state, , setData] = useAsyncResource(getNotificationChannels);
  // one save at a time: each sends the whole matrix, so overlapping answers could land out of order
  const [isSaving, setIsSaving] = useState(false);
  // null until the browser says: the switch shouldn't flip on in front of the user
  const [pushOn, setPushOn] = useState<boolean | null>(null);
  const [isTogglingPush, setIsTogglingPush] = useState(false);
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const [devicesVersion, setDevicesVersion] = useState(0);
  const support = detectPushSupport();
  useLoadGateHold(pushOn === null);

  useEffect(() => {
    currentPushEndpoint().then(
      (endpoint) => setPushOn(endpoint !== null),
      () => setPushOn(false),
    );
  }, []);

  if (!canView) return null;

  const save = async (current: NotificationChannels, next: Pick<NotificationChannels, "channels" | "event_channels">) => {
    // dropped rather than disabled: greying every switch for each save would flicker
    if (isSaving) return;
    setData({ ...current, ...next });
    setIsSaving(true);
    try {
      setData(await updateNotificationChannels(next));
    } catch (err) {
      setData(current);
      toast.error(getErrorMessage(err, t("profile.notifications.saveError")));
    } finally {
      setIsSaving(false);
    }
  };

  // a group's switch moves every type in it, those set apart too
  const setGroup = (current: NotificationChannels, group: string, channel: string, on: boolean) =>
    save(current, {
      channels: { ...current.channels, [group]: withChannel(current.channels[group] ?? [], channel, on) },
      event_channels: {
        ...current.event_channels,
        ...Object.fromEntries(
          typesOf(current, group)
            .filter((type) => type in current.event_channels)
            .map((type) => [type, withChannel(current.event_channels[type], channel, on)]),
        ),
      },
    });

  const setType = (current: NotificationChannels, group: string, type: string, channel: string, on: boolean) =>
    save(current, {
      channels: current.channels,
      event_channels: {
        ...current.event_channels,
        [type]: withChannel(channelsOf(current, group, type), channel, on),
      },
    });

  const togglePush = async (on: boolean) => {
    setIsTogglingPush(true);
    try {
      if (on) {
        const result = await enablePush(pushApi);
        if (result !== "subscribed") {
          toast.error(t(PUSH_ERRORS[result]));
          return;
        }
      } else {
        await disablePush(pushApi, { optOut: true });
      }
      setPushOn(on);
      setDevicesVersion((v) => v + 1);
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    } finally {
      setIsTogglingPush(false);
    }
  };

  const test = async () => {
    try {
      await sendTestPush();
      toast.success(t("profile.notifications.push.testSent"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    }
  };

  const pushStatus = (data: NotificationChannels) => {
    if (!data.is_push_configured)
      return (
        <span className="flex items-center gap-1.5 text-warning">
          <span className="size-1.5 rounded-full bg-current" />
          {t("profile.notifications.push.notConfigured")}
        </span>
      );
    if (support === "ios-needs-install") return t("profile.notifications.push.iosInstall");
    if (support === "unsupported") return t("profile.notifications.push.unsupported");
    return null;
  };

  // the bot's column only once Telegram is linked: until then it has nowhere to send
  const shownChannels = (data: NotificationChannels) =>
    data.available_channels.filter((channel) => channel !== "telegram" || data.telegram_available);

  const describeGroup = (data: NotificationChannels, group: string) => {
    const types = typesOf(data, group);
    const partial = shownChannels(data).flatMap((channel) => {
      const enabled = types.filter((type) => channelsOf(data, group, type).includes(channel)).length;
      return enabled > 0 && enabled < types.length
        ? [
            t("profile.notifications.partial", {
              channel: t(`profile.notifications.channels.${channel}` as ParseKeys),
              enabled,
              total: types.length,
            }),
          ]
        : [];
    });
    const inChat = data.telegram_available && data.chat_only_groups.some((other) => other === group);
    return (
      <>
        {t(`profile.notifications.groups.${group}.description` as ParseKeys)}
        {partial.length > 0 && <span className="block text-foreground/80">{partial.join(" · ")}</span>}
        {inChat && <span className="block text-primary">{t("profile.notifications.chatOnly")}</span>}
      </>
    );
  };

  return (
    <Section
      icon={Bell}
      title={t("profile.notifications.title")}
      description={t(
        state.kind === "ready" && !state.data.telegram_available
          ? "profile.notifications.descriptionPushOnly"
          : "profile.notifications.description",
      )}
    >
      {state.kind === "loading" && <Spinner size="card" />}
      {state.kind === "error" && <ErrorState text={t("common.loadError")} />}
      {state.kind === "ready" && (
        <>
          <SectionRows>
            <Row icon={BellRing} label={t("profile.notifications.push.label")} description={pushStatus(state.data)}>
              {pushStatus(state.data) === null && (
                <>
                  {pushOn && (
                    <Button variant="glass" size="sm" icon={Send} onClick={() => void test()}>
                      {t("profile.notifications.push.test")}
                    </Button>
                  )}
                  <Switch checked={pushOn ?? false} onChange={(on) => void togglePush(on)} disabled={isTogglingPush} />
                </>
              )}
            </Row>
            {state.data.telegram_available && (
              <Row
                icon={Send}
                label={t("profile.notifications.telegram.label")}
                description={t("profile.oauthAccounts.connected")}
              />
            )}
          </SectionRows>

          {/* SectionRows divided's line and spacing, the column heads outside the rows so no line follows them */}
          <div className="mt-2 border-t border-tint/[0.08] pt-2">
            {/* over the rows' switches: 48px each, 8px apart, 16px from the edge as in a Row; -mb-3 pulls the
                first row's switches up close under the heads */}
            <div className={`-mb-3 flex justify-end gap-2 pr-4 ${EYEBROW_CLASS}`}>
              {shownChannels(state.data).map((channel) => (
                <span key={channel} className="flex w-12 justify-center whitespace-nowrap">
                  {t(`profile.notifications.channels.${channel}` as ParseKeys)}
                </span>
              ))}
            </div>
            <SectionRows flush>
              {state.data.available_groups.map((group) => {
                const types = typesOf(state.data, group);
                const folds = types.length > 1;
                const isOpen = folds && openGroup === group;
                const title = t(`profile.notifications.groups.${group}.title` as ParseKeys);
                return (
                  <Row
                    key={group}
                    icon={notificationGroupIcon(group)}
                    label={
                      folds ? (
                        // beside the name, not in the Row's own column: that would push the switches under the text on a phone
                        <>
                          {title}
                          <ChevronDown
                            className={`size-3.5 shrink-0 text-muted-foreground transition-transform ${isOpen ? "rotate-180" : ""}`}
                          />
                        </>
                      ) : (
                        title
                      )
                    }
                    description={describeGroup(state.data, group)}
                    onClick={folds ? () => setOpenGroup(isOpen ? null : group) : undefined}
                    expanded={folds ? isOpen : undefined}
                    chevron={false}
                    panel={
                      <EventTypeRows eventTypes={types}>
                        {(type) =>
                          shownChannels(state.data).map((channel) => (
                            <Switch
                              key={channel}
                              checked={channelsOf(state.data, group, type).includes(channel)}
                              onChange={(on) => void setType(state.data, group, type, channel, on)}
                            />
                          ))
                        }
                      </EventTypeRows>
                    }
                  >
                    {shownChannels(state.data).map((channel) => (
                      // push stays switchable while not configured: the bell lists the chosen groups too
                      <Switch
                        key={channel}
                        checked={types.some((type) => channelsOf(state.data, group, type).includes(channel))}
                        onChange={(on) => void setGroup(state.data, group, channel, on)}
                      />
                    ))}
                  </Row>
                );
              })}
            </SectionRows>
          </div>

          {state.data.is_push_configured && support === "ready" && (
            <PushDevicesList
              version={devicesVersion}
              onRemoved={(endpoint) => {
                // disablePush unsubscribes the browser even when the server call fails
                void currentPushEndpoint()
                  .then((own) =>
                    own === endpoint
                      ? disablePush(pushApi, { optOut: true }).finally(() => setPushOn(false))
                      : undefined,
                  )
                  .catch(() => undefined);
              }}
            />
          )}
        </>
      )}
    </Section>
  );
}

function typesOf(data: NotificationChannels, group: string): string[] {
  return data.event_types[group] ?? [];
}

// a type follows its group until it's set apart
function channelsOf(data: NotificationChannels, group: string, type: string): string[] {
  return data.event_channels[type] ?? data.channels[group] ?? [];
}

function withChannel(channels: string[], channel: string, on: boolean): string[] {
  const others = channels.filter((other) => other !== channel);
  return on ? [...others, channel] : others;
}
