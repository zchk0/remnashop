import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from "@shared/api/http";
import type { ApiSchema } from "@shared/api/schemas";
import { allValues } from "@shared/lib/all-values";

export type NotificationChannels = ApiSchema<"NotificationChannelsResponse">;

export type NotificationChat = ApiSchema<"NotificationChatResponse">;

export type NotificationGroup = NotificationChat["group"];

export const NOTIFICATION_GROUPS = allValues<NotificationGroup>()([
  "security",
  "failures",
  "infrastructure",
  "broadcasts",
  "reports",
  "money",
  "customers",
  "subscriptions",
]);

export type PushSubscriptionItem = ApiSchema<"PushSubscriptionResponse">;

export type PushSubscriptionBody = ApiSchema<"SubscribePushRequest">;

export type NotificationSettings = ApiSchema<"NotificationSettingsResponse">;

type NotificationSettingsUpdate = ApiSchema<"UpdateNotificationSettingsRequest">;

export function getNotificationChannels(signal?: AbortSignal): Promise<NotificationChannels> {
  return apiGet<NotificationChannels>("/notifications/channels", signal);
}

export function updateNotificationChannels(
  body: ApiSchema<"UpdateNotificationChannelsRequest">,
): Promise<NotificationChannels> {
  return apiPut<NotificationChannels, ApiSchema<"UpdateNotificationChannelsRequest">>("/notifications/channels", body);
}

export function listNotificationChats(signal?: AbortSignal): Promise<ApiSchema<"NotificationChatListResponse">> {
  return apiGet<ApiSchema<"NotificationChatListResponse">>("/notifications/settings/chats", signal);
}

export function saveNotificationChat(
  group: NotificationGroup,
  body: ApiSchema<"SaveNotificationChatRequest">,
): Promise<NotificationChat> {
  return apiPut<NotificationChat, ApiSchema<"SaveNotificationChatRequest">>(
    `/notifications/settings/chats/${group}`,
    body,
  );
}

export function deleteNotificationChat(group: NotificationGroup): Promise<void> {
  return apiDelete<void>(`/notifications/settings/chats/${group}`);
}

export function testNotificationChat(group: NotificationGroup): Promise<void> {
  return apiPost<void, Record<string, never>>(`/notifications/settings/chats/${group}/actions/test`, {});
}

export function getPushPublicKey(): Promise<ApiSchema<"PushPublicKeyResponse">> {
  return apiGet<ApiSchema<"PushPublicKeyResponse">>("/notifications/push/public-key");
}

export function listPushSubscriptions(signal?: AbortSignal): Promise<ApiSchema<"PushSubscriptionListResponse">> {
  return apiGet<ApiSchema<"PushSubscriptionListResponse">>("/notifications/push-subscriptions", signal);
}

export function subscribePush(body: PushSubscriptionBody): Promise<PushSubscriptionItem> {
  return apiPost<PushSubscriptionItem, PushSubscriptionBody>("/notifications/push-subscriptions", body);
}

export function deletePushSubscription(id: number): Promise<void> {
  return apiDelete<void>(`/notifications/push-subscriptions/${id}`);
}

export function sendTestPush(): Promise<ApiSchema<"TestPushResponse">> {
  return apiPost<ApiSchema<"TestPushResponse">, Record<string, never>>("/notifications/push-subscriptions/actions/test", {});
}

export function getNotificationSettings(signal?: AbortSignal): Promise<NotificationSettings> {
  return apiGet<NotificationSettings>("/notifications/settings", signal);
}

export function updateNotificationSettings(body: NotificationSettingsUpdate): Promise<NotificationSettings> {
  return apiPatch<NotificationSettings, ApiSchema<"UpdateNotificationSettingsRequest">>("/notifications/settings", body);
}

export function generateVapidKeys(): Promise<NotificationSettings> {
  return apiPost<NotificationSettings, Record<string, never>>(
    "/notifications/settings/actions/generate-vapid-keys",
    {},
  );
}
