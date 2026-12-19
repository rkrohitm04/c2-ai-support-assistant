import { apiClient } from "./client";

export interface AssistantChatRequest {
  message: string;
  session_id?: string | null;
}

export interface AssistantChatResponse {
  session_id: string;
  reply: string;
  route: string;
  sources: string[];
  tools_used: string[];
  requires_confirmation: boolean;
  pending_action: Record<string, unknown> | null;
  degraded: boolean;
}

export interface ConversationMessage {
  id: number;
  role: string;
  content: string;
  created_at: string;
}

export interface ConversationSession {
  id: string;
  title: string;
  summary: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationSessionDetail extends ConversationSession {
  messages: ConversationMessage[];
}

function userHeaders(userId?: number): Record<string, string> | undefined {
  return userId ? { "X-User-Id": String(userId) } : undefined;
}

export async function sendAssistantMessage(
  payload: AssistantChatRequest,
  userId?: number,
): Promise<AssistantChatResponse> {
  const { data } = await apiClient.post<AssistantChatResponse>(
    "/assistant/chat",
    payload,
    { headers: userHeaders(userId) },
  );
  return data;
}

export async function listAssistantSessions(
  userId?: number,
): Promise<ConversationSession[]> {
  const { data } = await apiClient.get<ConversationSession[]>("/assistant/sessions", {
    headers: userHeaders(userId),
  });
  return data;
}

export async function getAssistantSession(
  sessionId: string,
  userId?: number,
): Promise<ConversationSessionDetail> {
  const { data } = await apiClient.get<ConversationSessionDetail>(
    `/assistant/sessions/${encodeURIComponent(sessionId)}`,
    { headers: userHeaders(userId) },
  );
  return data;
}

export async function deleteAssistantSession(
  sessionId: string,
  userId?: number,
): Promise<void> {
  await apiClient.delete(`/assistant/sessions/${encodeURIComponent(sessionId)}`, {
    headers: userHeaders(userId),
  });
}
