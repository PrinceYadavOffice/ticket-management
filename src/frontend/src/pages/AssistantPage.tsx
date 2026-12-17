import { useEffect, useRef, useState, type FormEvent } from 'react';

import {
  fetchChatHistory,
  sendChat,
  type ChatSource,
  type ChatToolCall,
} from '../api/assistant';
import { useActingUser } from '../context/ActingUserContext';

interface Bubble {
  role: 'user' | 'assistant';
  content: string;
  sources?: ChatSource[];
  toolCalls?: ChatToolCall[];
  isError?: boolean;
}

const sessionKey = (userId: number) => `assistant.session.${userId}`;

const EXAMPLES = [
  'What is your SLA policy?',
  'My issue is affecting all users. What priority should I select?',
  'Show my recent tickets',
  'Create a ticket for an issue with login',
];

export default function AssistantPage() {
  const { currentUser, currentUserId } = useActingUser();
  const [bubbles, setBubbles] = useState<Bubble[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [awaitingConfirm, setAwaitingConfirm] = useState(false);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const endRef = useRef<HTMLDivElement | null>(null);

  // Each user has their own chat. Switching user loads that user's last chat.
  useEffect(() => {
    setBubbles([]);
    setSessionId(null);
    setAwaitingConfirm(false);
    if (currentUserId == null) return;
    const stored = localStorage.getItem(sessionKey(currentUserId));
    if (!stored) return;
    let cancelled = false;
    fetchChatHistory(stored)
      .then((history) => {
        if (cancelled) return;
        setSessionId(history.id);
        setBubbles(history.messages);
        setAwaitingConfirm(history.pendingAction != null);
      })
      .catch(() => localStorage.removeItem(sessionKey(currentUserId)));
    return () => {
      cancelled = true;
    };
  }, [currentUserId]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: 'end' });
  }, [bubbles, busy]);

  async function send(message: string, confirm?: boolean) {
    if (busy || currentUserId == null) return;
    const shown = message || (confirm ? 'Yes, confirm.' : 'No, cancel.');
    setBubbles((prev) => [...prev, { role: 'user', content: shown }]);
    setInput('');
    setBusy(true);
    try {
      const reply = await sendChat({ message, sessionId, confirm });
      setSessionId(reply.sessionId);
      localStorage.setItem(sessionKey(currentUserId), reply.sessionId);
      setAwaitingConfirm(reply.status === 'needs_confirmation');
      setBubbles((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: reply.reply,
          sources: reply.sources,
          toolCalls: reply.toolCalls,
          isError: reply.status === 'error',
        },
      ]);
    } catch (err) {
      setAwaitingConfirm(false);
      setBubbles((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: err instanceof Error ? err.message : 'Something went wrong.',
          isError: true,
        },
      ]);
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const text = input.trim();
    if (text) void send(text);
  }

  function newChat() {
    if (currentUserId != null) localStorage.removeItem(sessionKey(currentUserId));
    setBubbles([]);
    setSessionId(null);
    setAwaitingConfirm(false);
  }

  return (
    <section className="assistant">
      <div className="assistant-head">
        <h2>Support Assistant</h2>
        <button type="button" className="btn btn-secondary" onClick={newChat} disabled={busy}>
          New chat
        </button>
      </div>
      <p className="assistant-hint">
        Chatting as <strong>{currentUser?.name ?? 'nobody'}</strong>. The assistant only sees
        tickets this user is allowed to see, and asks before changing anything.
      </p>

      <div className="chat-log" aria-live="polite">
        {bubbles.length === 0 && (
          <div className="chat-examples">
            <p>Try asking:</p>
            {EXAMPLES.map((example) => (
              <button key={example} type="button" onClick={() => void send(example)} disabled={busy}>
                {example}
              </button>
            ))}
          </div>
        )}
        {bubbles.map((bubble, index) => (
          <div
            key={index}
            className={`chat-bubble ${bubble.role}${bubble.isError ? ' error' : ''}`}
          >
            <div className="chat-text">{bubble.content}</div>
            {bubble.toolCalls && bubble.toolCalls.length > 0 && (
              <div className="chat-meta">
                Tools: {bubble.toolCalls.map((t) => `${t.name}${t.ok ? '' : ' (failed)'}`).join(', ')}
              </div>
            )}
            {bubble.sources && bubble.sources.length > 0 && (
              <div className="chat-meta">
                Sources: {bubble.sources.map((s) => s.source).join(', ')}
              </div>
            )}
          </div>
        ))}
        {busy && <div className="chat-bubble assistant pending">Thinking…</div>}
        <div ref={endRef} />
      </div>

      {awaitingConfirm && !busy && (
        <div className="chat-confirm">
          <button type="button" className="btn btn-primary" onClick={() => void send('', true)}>
            Yes, confirm
          </button>
          <button type="button" className="btn btn-secondary" onClick={() => void send('', false)}>
            No, cancel
          </button>
        </div>
      )}

      <form className="chat-form" onSubmit={onSubmit}>
        <input
          aria-label="Message"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder="Ask about policies or your tickets…"
          maxLength={2000}
          disabled={busy || currentUserId == null}
        />
        <button type="submit" className="btn btn-primary" disabled={busy || !input.trim() || currentUserId == null}>
          Send
        </button>
      </form>
    </section>
  );
}
