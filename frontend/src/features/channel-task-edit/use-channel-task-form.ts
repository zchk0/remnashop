import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  CHANNEL_URL_PREFIX,
  createChannelTask,
  lookupTaskChannel,
  TASK_DAYS_MAX,
  TASK_MAX_CLAIMS_MAX,
  updateChannelTask,
  type ChannelTask,
} from "@entities/tasker/api";
import { ApiError, getErrorMessage } from "@shared/api/http";
import { parseOptionalInt } from "@shared/lib/number-input";
import { toast } from "@shared/lib/toast";
import { useFieldValidation } from "@shared/lib/use-field-validation";

type FieldName = "title" | "channelId" | "channelUrl" | "days" | "discount" | "reward" | "trialDays" | "maxClaims";

const CHANNEL_ID_FORMAT = /^-\d+$/;
const DISCOUNT_MAX = 100;

export type ChannelTaskFormState = ReturnType<typeof useChannelTaskForm>;

function draftOf(task: ChannelTask | null) {
  const optional = (value: number | null | undefined) => (value == null ? "" : String(value));
  return {
    title: task?.title ?? "",
    channelId: optional(task?.channel_id),
    channelUrl: task?.channel_url ?? "",
    // 0 is "not a part of the reward", an empty field
    days: optional(task?.days || null),
    discount: optional(task?.discount || null),
    resetTraffic: task?.reset_traffic ?? false,
    planId: optional(task?.plan_id),
    trialPlanId: optional(task?.trial_plan_id),
    trialDays: optional(task?.trial_days),
    maxClaims: optional(task?.max_claims),
    isActive: task?.is_active ?? false,
  };
}

/** task: null creates one. */
export function useChannelTaskForm(task: ChannelTask | null, onSaved: (task: ChannelTask) => void) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(() => draftOf(task));
  const [reference, setReference] = useState("");
  const [foundTitle, setFoundTitle] = useState<string | null>(null);
  const [isLookingUp, setIsLookingUp] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  // rewards for the channel are given or being given: the backend refuses another one
  const [isChannelLocked, setIsChannelLocked] = useState((task?.claims_count ?? 0) > 0);
  const validation = useFieldValidation<FieldName>();

  const patch = (changes: Partial<typeof draft>) => setDraft((prev) => ({ ...prev, ...changes }));

  const rangeError = (value: string, min: number, max: number): string | null => {
    const parsed = parseOptionalInt(value, min);
    if (parsed === undefined) return t("errors.validation.min", { min });
    return parsed !== null && parsed > max ? t("errors.validation.max", { max }) : null;
  };

  const days = parseOptionalInt(draft.days, 0) ?? 0;
  const discount = parseOptionalInt(draft.discount, 0) ?? 0;
  const channelUrl = draft.channelUrl.trim();
  const channelPath = channelUrl.startsWith(CHANNEL_URL_PREFIX) ? channelUrl.slice(CHANNEL_URL_PREFIX.length) : "";

  // what tasker/rules.py checks
  const errors: Record<FieldName, string | null> = {
    title: draft.title.trim() ? null : t("errors.validation.required"),
    channelId: CHANNEL_ID_FORMAT.test(draft.channelId.trim()) ? null : t("tasker.form.channelIdInvalid"),
    channelUrl: channelPath.replaceAll("/", "").trim() ? null : t("tasker.form.channelUrlInvalid"),
    days: rangeError(draft.days, 0, TASK_DAYS_MAX),
    discount: rangeError(draft.discount, 0, DISCOUNT_MAX),
    reward: days || discount || draft.resetTraffic ? null : t("apiErrors.CHANNEL_TASK_REWARD_REQUIRED"),
    trialDays: days && draft.trialPlanId ? rangeError(draft.trialDays, 1, TASK_DAYS_MAX) : null,
    maxClaims: rangeError(draft.maxClaims, 1, TASK_MAX_CLAIMS_MAX),
  };
  const shown = (name: FieldName) => validation.visible(name, errors[name]);

  const lookup = async () => {
    setIsLookingUp(true);
    try {
      const channel = await lookupTaskChannel(reference.trim());
      setFoundTitle(channel.title);
      const channelId = String(channel.channel_id);
      setDraft((prev) => ({
        ...prev,
        channelId,
        // a private channel has no public link; another channel's one must not stay
        channelUrl: channel.channel_url ?? (prev.channelId.trim() === channelId ? prev.channelUrl : ""),
        title: prev.title.trim() ? prev.title : channel.title,
      }));
      if (channel.channel_url === null) toast.info(t("tasker.form.privateChannel"));
    } catch (err) {
      setFoundTitle(null);
      toast.error(getErrorMessage(err, t("tasker.form.lookupError")));
    } finally {
      setIsLookingUp(false);
    }
  };

  const submit = async () => {
    validation.submit();
    if (Object.values(errors).some((error) => error !== null)) return;
    // both plans only matter with days: without them nothing is issued on a plan
    const trialPlanId = days && draft.trialPlanId ? Number(draft.trialPlanId) : null;
    const payload = {
      title: draft.title.trim(),
      channel_id: Number(draft.channelId),
      channel_url: channelUrl,
      days,
      discount,
      reset_traffic: draft.resetTraffic,
      max_claims: parseOptionalInt(draft.maxClaims, 1) ?? null,
      plan_id: days && draft.planId ? Number(draft.planId) : null,
      trial_plan_id: trialPlanId,
      trial_days: trialPlanId === null ? null : (parseOptionalInt(draft.trialDays, 1) ?? null),
    };
    setIsSubmitting(true);
    try {
      const saved = task
        ? await updateChannelTask(task.id, payload)
        : await createChannelTask({ ...payload, is_active: draft.isActive });
      toast.success(t(task ? "tasker.form.updated" : "tasker.form.created"));
      onSaved(saved);
    } catch (err) {
      if (task && err instanceof ApiError && err.code === "CHANNEL_TASK_CHANNEL_LOCKED") {
        // someone took the task while the form was open
        setIsChannelLocked(true);
        patch({ channelId: String(task.channel_id), channelUrl: task.channel_url });
      }
      toast.error(getErrorMessage(err, t("tasker.form.error")));
    } finally {
      setIsSubmitting(false);
    }
  };

  return {
    isNew: task === null,
    draft,
    patch,
    hasDays: days > 0,
    shown,
    touch: validation.touch,
    reference,
    setReference,
    foundTitle,
    isLookingUp,
    lookup,
    isChannelLocked,
    isSubmitting,
    submit,
  };
}
