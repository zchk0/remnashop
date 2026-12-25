import type { ParseKeys } from "i18next";
import { Send, Trash2 } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { deleteNotificationChat, saveNotificationChat, testNotificationChat } from "@entities/notifications/api";
import type { NotificationChat, NotificationGroup } from "@entities/notifications/api";
import { EventTypeRows } from "@entities/notifications/EventTypeRows";
import { notificationGroupIcon } from "@entities/notifications/groups";
import { getErrorMessage } from "@shared/api/http";
import { blockNonIntegerKeys } from "@shared/lib/number-input";
import { toast } from "@shared/lib/toast";
import { useFieldValidation } from "@shared/lib/use-field-validation";
import { Button } from "@shared/ui/Button";
import { ChoiceChip } from "@shared/ui/ChoiceChip";
import { ConfirmDialog } from "@shared/ui/ConfirmDialog";
import { Field } from "@shared/ui/glass/Field";
import { Input } from "@shared/ui/glass/Input";
import { Row } from "@shared/ui/glass/Row";
import { Switch } from "@shared/ui/glass/Switch";
import { SaveFooter } from "@shared/ui/SaveFooter";

interface Draft {
  chat: string;
  topicId: string;
  alsoPersonal: boolean;
  disabled: string[];
}

// the backend's Integer column
const TOPIC_ID_MAX = 2_147_483_647;

const toDraft = (chat: NotificationChat | undefined): Draft => ({
  chat: chat ? String(chat.chat_id) : "",
  topicId: chat?.topic_id ? String(chat.topic_id) : "",
  alsoPersonal: chat?.also_personal ?? false,
  disabled: chat?.disabled_event_types ?? [],
});

const isSame = (a: Draft, b: Draft) =>
  a.chat.trim() === b.chat &&
  a.topicId === b.topicId &&
  a.alsoPersonal === b.alsoPersonal &&
  a.disabled.length === b.disabled.length &&
  a.disabled.every((type) => b.disabled.includes(type));

interface NotificationChatRowProps {
  group: NotificationGroup;
  eventTypes: string[];
  saved: NotificationChat | undefined;
  /** the other groups' chats, offered as one-press choices */
  known: NotificationChat[];
  canManage: boolean;
  onChange: (group: NotificationGroup, chat: NotificationChat | null) => void;
}

export function NotificationChatRow({ group, eventTypes, saved, known, canManage, onChange }: NotificationChatRowProps) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [draft, setDraft] = useState(() => toDraft(saved));
  const [isSaving, setIsSaving] = useState(false);
  const [isTesting, setIsTesting] = useState(false);
  const [isConfirming, setIsConfirming] = useState(false);
  const validation = useFieldValidation<"chat" | "topicId">();
  const id = useId();

  const patch = (change: Partial<Draft>) => setDraft((current) => ({ ...current, ...change }));
  const dirty = !isSame(draft, toDraft(saved));
  const topic = Number(draft.topicId);
  const chatError = draft.chat.trim() === "" ? t("errors.validation.required") : null;
  const topicError =
    draft.topicId !== "" && (!Number.isInteger(topic) || topic < 1 || topic > TOPIC_ID_MAX)
      ? t("errors.invalidNumber")
      : null;
  const chatShown = validation.visible("chat", chatError);
  const topicShown = validation.visible("topicId", topicError);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!dirty || isSaving) return;
    validation.submit();
    if (chatError !== null || topicError !== null) return;
    setIsSaving(true);
    try {
      const chat = await saveNotificationChat(group, {
        chat: draft.chat.trim(),
        topic_id: draft.topicId === "" ? null : topic,
        also_personal: draft.alsoPersonal,
        disabled_event_types: draft.disabled,
      });
      validation.reset();
      setDraft(toDraft(chat));
      onChange(group, chat);
      toast.success(t("common.saved"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    } finally {
      setIsSaving(false);
    }
  };

  const test = async () => {
    setIsTesting(true);
    try {
      await testNotificationChat(group);
      toast.success(t("settings.notificationChats.testSent"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    } finally {
      setIsTesting(false);
    }
  };

  const remove = async () => {
    setIsConfirming(false);
    try {
      await deleteNotificationChat(group);
      validation.reset();
      setDraft(toDraft(undefined));
      onChange(group, null);
      toast.success(t("settings.notificationChats.removed"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    }
  };

  const describe = (chat: NotificationChat) =>
    [
      chat.chat_title,
      chat.topic_id !== null && t("settings.notificationChats.topic", { id: chat.topic_id }),
      t(chat.also_personal ? "settings.notificationChats.alsoPersonal" : "settings.notificationChats.chatOnly"),
      chat.disabled_event_types.length > 0 &&
        t("settings.notificationChats.enabledTypes", {
          enabled: eventTypes.filter((type) => !chat.disabled_event_types.includes(type)).length,
          total: eventTypes.length,
        }),
    ]
      .filter(Boolean)
      .join(" · ");

  return (
    <>
      <Row
        icon={notificationGroupIcon(group)}
        label={t(`profile.notifications.groups.${group}.title` as ParseKeys)}
        description={saved ? describe(saved) : t("settings.notificationChats.notConfigured")}
        onClick={canManage ? () => setExpanded((open) => !open) : undefined}
        expanded={canManage ? expanded : undefined}
        onSubmit={canManage ? (event) => void save(event) : undefined}
        panel={
          canManage && (
            <>
              {known.length > 0 && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-muted-foreground">{t("settings.notificationChats.known")}</span>
                  {known.map((chat) => (
                    <ChoiceChip
                      key={`${chat.chat_id}:${chat.topic_id}`}
                      size="sm"
                      active={draft.chat.trim() === String(chat.chat_id) && draft.topicId === String(chat.topic_id ?? "")}
                      onClick={() => patch({ chat: String(chat.chat_id), topicId: String(chat.topic_id ?? "") })}
                      className="max-w-full"
                    >
                      <span className="truncate px-1.5">
                        {chat.chat_title}
                        {chat.topic_id !== null && ` · ${t("settings.notificationChats.topic", { id: chat.topic_id })}`}
                      </span>
                    </ChoiceChip>
                  ))}
                </div>
              )}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field
                  label={t("settings.notificationChats.chatLabel")}
                  htmlFor={`${id}-chat`}
                  required
                  hint={t("settings.notificationChats.chatHint")}
                  error={chatShown}
                >
                  <Input
                    id={`${id}-chat`}
                    value={draft.chat}
                    onChange={(event) => {
                      const chat = event.target.value;
                      // a link may name its own topic, and the one typed before would win over it
                      patch(chat.includes("t.me/") ? { chat, topicId: "" } : { chat });
                    }}
                    onBlur={validation.touch("chat")}
                    aria-invalid={chatShown !== undefined}
                    placeholder="-1001234567890"
                    maxLength={255}
                    autoComplete="off"
                  />
                </Field>
                <Field
                  label={t("settings.notificationChats.topicLabel")}
                  htmlFor={`${id}-topic`}
                  hint={t("settings.notificationChats.topicHint")}
                  error={topicShown}
                >
                  <Input
                    id={`${id}-topic`}
                    type="number"
                    min={1}
                    step="1"
                    onKeyDown={blockNonIntegerKeys}
                    value={draft.topicId}
                    onChange={(event) => patch({ topicId: event.target.value })}
                    onBlur={validation.touch("topicId")}
                    aria-invalid={topicShown !== undefined}
                    autoComplete="off"
                  />
                </Field>
              </div>
              <div className="flex items-center gap-3 pr-0.5">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-foreground">{t("settings.notificationChats.personalLabel")}</p>
                  <p className="text-xs text-muted-foreground">{t("settings.notificationChats.personalHint")}</p>
                </div>
                <Switch checked={draft.alsoPersonal} onChange={(alsoPersonal) => patch({ alsoPersonal })} />
              </div>
              {eventTypes.length > 1 && (
                <div className="flex flex-col gap-1">
                  <p className="text-sm font-medium text-foreground">{t("settings.notificationChats.typesLabel")}</p>
                  <p className="text-xs text-muted-foreground">{t("settings.notificationChats.typesHint")}</p>
                  <EventTypeRows eventTypes={eventTypes} flush>
                    {(type) => (
                      <Switch
                        checked={!draft.disabled.includes(type)}
                        onChange={(on) =>
                          patch({ disabled: on ? draft.disabled.filter((other) => other !== type) : [...draft.disabled, type] })
                        }
                      />
                    )}
                  </EventTypeRows>
                </div>
              )}
              <SaveFooter
                flush
                dirty={dirty}
                saving={isSaving}
                beside={
                  saved && (
                    <>
                      <Button variant="glass" icon={Send} isLoading={isTesting} disabled={dirty} onClick={() => void test()}>
                        {t("settings.notificationChats.test")}
                      </Button>
                      <Button variant="glassDanger" icon={Trash2} onClick={() => setIsConfirming(true)}>
                        {t("settings.notificationChats.remove")}
                      </Button>
                    </>
                  )
                }
              />
            </>
          )
        }
      />
      {isConfirming && (
        <ConfirmDialog
          title={t("settings.notificationChats.removeTitle")}
          message={t("settings.notificationChats.removeMessage")}
          confirmLabel={t("settings.notificationChats.remove")}
          cancelLabel={t("common.cancel")}
          danger
          onConfirm={() => void remove()}
          onCancel={() => setIsConfirming(false)}
        />
      )}
    </>
  );
}
