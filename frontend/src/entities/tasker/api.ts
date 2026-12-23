import { apiDelete, apiGet, apiPatch, apiPost } from "@shared/api/http";
import type { ApiSchema } from "@shared/api/schemas";

// mirror the backend's tasker/dto.py and api/schemas.py
export const TASK_TITLE_MAX_LENGTH = 128;
export const TASK_DAYS_MAX = 3650;
export const TASK_MAX_CLAIMS_MAX = 2147483647;
export const CHANNEL_URL_PREFIX = "https://t.me/";
export const CHANNEL_URL_MAX_LENGTH = 255;
export const BUTTON_TEXT_MAX_LENGTH = 64;
export const SUBSCRIBER_PRICE_MAX_LENGTH = 80;

const TASK_CLAIMS_PAGE_SIZE = 20;

export type TaskerAudience = ApiSchema<"TaskerAudience">;
export type TaskClaimStatus = ApiSchema<"TaskClaimStatus">;
export type TaskClaimOutcome = ApiSchema<"TaskClaimOutcome">;
export type ChannelTask = ApiSchema<"ChannelTaskResponse">;
export type TaskClaim = ApiSchema<"TaskClaimResponse">;

export function listChannelTasks(signal?: AbortSignal): Promise<ChannelTask[]> {
  return apiGet<ApiSchema<"ChannelTaskListResponse">>("/tasker/tasks", signal).then((response) => response.items);
}

export function getChannelTask(taskId: number, signal?: AbortSignal): Promise<ChannelTask> {
  return apiGet<ChannelTask>(`/tasker/tasks/${taskId}`, signal);
}

export type CreateChannelTaskRequest = ApiSchema<"CreateChannelTaskRequest">;

export function createChannelTask(payload: CreateChannelTaskRequest): Promise<ChannelTask> {
  return apiPost<ChannelTask, CreateChannelTaskRequest>("/tasker/tasks", payload);
}

export type UpdateChannelTaskRequest = ApiSchema<"UpdateChannelTaskRequest">;

export function updateChannelTask(taskId: number, payload: UpdateChannelTaskRequest): Promise<ChannelTask> {
  return apiPatch<ChannelTask, UpdateChannelTaskRequest>(`/tasker/tasks/${taskId}`, payload);
}

export function deleteChannelTask(taskId: number): Promise<void> {
  return apiDelete<void>(`/tasker/tasks/${taskId}`);
}

export function resetTaskCompletions(taskId: number): Promise<ChannelTask> {
  return apiPost<ChannelTask, Record<string, never>>(`/tasker/tasks/${taskId}/actions/reset-completions`, {});
}

export type TaskChannel = ApiSchema<"TaskChannelResponse">;

export function lookupTaskChannel(reference: string): Promise<TaskChannel> {
  return apiPost<TaskChannel, ApiSchema<"LookupTaskChannelRequest">>("/tasker/actions/lookup-channel", { reference });
}

export interface TaskClaimFilters {
  taskId?: number;
  status?: TaskClaimStatus;
}

export function listTaskClaims(
  filters: TaskClaimFilters,
  page: number,
  signal?: AbortSignal,
): Promise<ApiSchema<"TaskClaimPageResponse">> {
  const params = new URLSearchParams({ page: String(page), page_size: String(TASK_CLAIMS_PAGE_SIZE) });
  if (filters.taskId !== undefined) params.set("task_id", String(filters.taskId));
  if (filters.status) params.set("status", filters.status);
  return apiGet<ApiSchema<"TaskClaimPageResponse">>(`/tasker/claims?${params.toString()}`, signal);
}

export function retryTaskClaim(claimId: number): Promise<TaskClaimOutcome> {
  return apiPost<ApiSchema<"TaskClaimOutcomeResponse">, Record<string, never>>(
    `/tasker/claims/${claimId}/actions/retry`,
    {},
  ).then((response) => response.outcome);
}

export function closeTaskClaim(claimId: number): Promise<void> {
  return apiPost<void, Record<string, never>>(`/tasker/claims/${claimId}/actions/close`, {});
}

export type TaskerSummary = ApiSchema<"TaskerSummaryResponse">;

export function getTaskerSummary(signal?: AbortSignal): Promise<TaskerSummary> {
  return apiGet<TaskerSummary>("/tasker/summary", signal);
}

export type TaskerSettings = ApiSchema<"TaskerSettingsResponse">;
export type UpdateTaskerSettingsRequest = ApiSchema<"UpdateTaskerSettingsRequest">;

export function getTaskerSettings(signal?: AbortSignal): Promise<TaskerSettings> {
  return apiGet<TaskerSettings>("/tasker/settings", signal);
}

export function updateTaskerSettings(payload: UpdateTaskerSettingsRequest): Promise<TaskerSettings> {
  return apiPatch<TaskerSettings, UpdateTaskerSettingsRequest>("/tasker/settings", payload);
}
