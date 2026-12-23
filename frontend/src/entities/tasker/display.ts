import type { ParseKeys, TFunction } from "i18next";

import type { ChannelTask, TaskClaim } from "@entities/tasker/api";
import i18n from "@shared/i18n";
import type { BadgeTone } from "@shared/ui/Badge";

type Reward = Pick<ChannelTask, "days" | "discount" | "reset_traffic">;

/** "+7 days · 10% off · traffic reset" */
export function describeTaskReward(reward: Reward, t: TFunction): string {
  const parts = [
    reward.days > 0 && t("tasker.reward.days", { count: reward.days }),
    reward.discount > 0 && t("tasker.reward.discount", { percent: reward.discount }),
    reward.reset_traffic && t("tasker.reward.resetTraffic"),
  ].filter((part) => part !== false);
  return parts.join(" · ") || t("common.none");
}

type ChannelTaskState = "active" | "full" | "off";

export function channelTaskState(task: ChannelTask): ChannelTaskState {
  if (!task.is_active) return "off";
  return task.is_full ? "full" : "active";
}

export const TASK_STATE_TONE: Record<ChannelTaskState, BadgeTone> = { active: "success", full: "warning", off: "neutral" };

type TaskClaimState = "completed" | "running" | "waiting" | "review";

/** A pending claim: being given now, waiting for the next attempt, or left to an admin. */
export function taskClaimState(claim: TaskClaim): TaskClaimState {
  if (claim.status === "completed") return "completed";
  if (claim.next_attempt_at === null) return "review";
  // an attempt clears the last error and holds the claim until next_attempt_at; past it the attempt is dead
  return claim.last_error === null && Date.parse(claim.next_attempt_at) > Date.now() ? "running" : "waiting";
}

export const TASK_CLAIM_STATE_TONE: Record<TaskClaimState, BadgeTone> = {
  completed: "success",
  running: "accent",
  waiting: "warning",
  review: "error",
};

/** The stored reason is an ErrorCode, or an exception's class name with no translation. */
export function describeClaimError(reason: string, t: TFunction): string {
  const key = `apiErrors.${reason}`;
  return i18n.exists(key) ? t(key as ParseKeys, { detail: "" }).trim() : reason;
}
