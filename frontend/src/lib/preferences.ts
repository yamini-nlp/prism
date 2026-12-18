const PROFILE_STORAGE_PREFIX = "prism_profile_display_name";
const NOTIFICATIONS_STORAGE_PREFIX = "prism_notification_prefs";

export interface NotificationPrefs {
  evaluationComplete: boolean;
  ingestionErrors: boolean;
}

export const DEFAULT_NOTIFICATION_PREFS: NotificationPrefs = {
  evaluationComplete: true,
  ingestionErrors: true,
};

export function profileStorageKey(userId: string): string {
  return `${PROFILE_STORAGE_PREFIX}:${userId}`;
}

export function notificationsStorageKey(userId: string): string {
  return `${NOTIFICATIONS_STORAGE_PREFIX}:${userId}`;
}

export function loadDisplayName(userId: string | null | undefined): string {
  if (typeof window === "undefined" || !userId) return "";
  try {
    return localStorage.getItem(profileStorageKey(userId)) || "";
  } catch {
    return "";
  }
}

export function loadNotificationPrefs(userId: string | null | undefined): NotificationPrefs {
  if (typeof window === "undefined" || !userId) return DEFAULT_NOTIFICATION_PREFS;
  try {
    const raw = localStorage.getItem(notificationsStorageKey(userId));
    if (!raw) return DEFAULT_NOTIFICATION_PREFS;
    const parsed = JSON.parse(raw);
    return {
      evaluationComplete: typeof parsed.evaluationComplete === "boolean" ? parsed.evaluationComplete : DEFAULT_NOTIFICATION_PREFS.evaluationComplete,
      ingestionErrors: typeof parsed.ingestionErrors === "boolean" ? parsed.ingestionErrors : DEFAULT_NOTIFICATION_PREFS.ingestionErrors,
    };
  } catch {
    return DEFAULT_NOTIFICATION_PREFS;
  }
}
