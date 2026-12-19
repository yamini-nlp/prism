export function conversationResetStorageKey(userId: string | null | undefined): string {
  const user = userId || "anonymous";
  return `prism_workspace_conversation_reset:${user}`;
}

export function queryLogStorageKey(userId: string | null | undefined): string {
  return userId ? `prism_query_log:${userId}` : "prism_query_log:anonymous";
}
