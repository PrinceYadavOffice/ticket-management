import { apiRequest } from './client';

export interface ChatSource {
  source: string;
  title: string;
  score: number;
}

export interface ChatToolCall {
  name: string;
  ok: boolean;
}

export interface ChatReply {
  sessionId: string;
  reply: string;
  status: 'ok' | 'needs_confirmation' | 'error';
  pendingAction: { tool: string; args: Record<string, unknown> } | null;
  sources: ChatSource[];
  toolCalls: ChatToolCall[];
}

export interface ChatHistoryMessage {
  id: number;
  role: 'user' | 'assistant';
  content: string;
  sources?: ChatSource[];
  toolCalls?: ChatToolCall[];
}

export interface ChatHistory {
  id: string;
  pendingAction: ChatReply['pendingAction'];
  messages: ChatHistoryMessage[];
}

export function sendChat(body: {
  message?: string;
  sessionId?: string | null;
  confirm?: boolean;
}): Promise<ChatReply> {
  return apiRequest<ChatReply>('/api/assistant/chat', {
    method: 'POST',
    requireActingUser: true,
    body: {
      message: body.message ?? '',
      ...(body.sessionId ? { sessionId: body.sessionId } : {}),
      ...(body.confirm !== undefined ? { confirm: body.confirm } : {}),
    },
  });
}

export function fetchChatHistory(sessionId: string): Promise<ChatHistory> {
  return apiRequest<ChatHistory>(`/api/assistant/sessions/${sessionId}`, {
    requireActingUser: true,
  });
}
