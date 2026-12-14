import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ActingUserProvider } from '../context/ActingUserContext';
import { mockUsers } from '../test/testUtils';
import AssistantPage from './AssistantPage';

const chatBodies: Array<Record<string, unknown>> = [];

function mockApi(replies: Array<Record<string, unknown>>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      let data: unknown = mockUsers;
      if (url.includes('/api/assistant/chat')) {
        chatBodies.push(JSON.parse(String(init?.body)));
        data = replies.shift();
      }
      return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => data };
    }),
  );
}

function renderPage() {
  return render(
    <MemoryRouter>
      <ActingUserProvider>
        <AssistantPage />
      </ActingUserProvider>
    </MemoryRouter>,
  );
}

describe('AssistantPage', () => {
  beforeEach(() => {
    chatBodies.length = 0;
    localStorage.clear();
  });
  afterEach(() => vi.unstubAllGlobals());

  it('sends a message and shows the reply with its sources', async () => {
    mockApi([
      {
        sessionId: 's1',
        reply: 'P1 response target is 30 minutes.',
        status: 'ok',
        pendingAction: null,
        sources: [{ source: '02_priority_and_sla.md', title: 'SLA', score: 0.8 }],
        toolCalls: [{ name: 'search_knowledge_base', ok: true }],
      },
    ]);
    renderPage();
    const input = await screen.findByLabelText('Message');
    await waitFor(() => expect(input).not.toBeDisabled());
    await userEvent.type(input, 'What is the SLA?');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(await screen.findByText('P1 response target is 30 minutes.')).toBeInTheDocument();
    expect(screen.getByText(/Sources: 02_priority_and_sla.md/)).toBeInTheDocument();
    expect(chatBodies[0]).toEqual({ message: 'What is the SLA?' });
  });

  it('shows Confirm / Cancel only when the assistant asks, and sends the decision', async () => {
    mockApi([
      {
        sessionId: 's1',
        reply: 'Please confirm. I am about to create this ticket.',
        status: 'needs_confirmation',
        pendingAction: { tool: 'create_ticket', args: {} },
        sources: [],
        toolCalls: [],
      },
      { sessionId: 's1', reply: 'Done. Ticket #7 was created.', status: 'ok', pendingAction: null, sources: [], toolCalls: [] },
    ]);
    renderPage();
    const input = await screen.findByLabelText('Message');
    await waitFor(() => expect(input).not.toBeDisabled());
    expect(screen.queryByRole('button', { name: 'Yes, confirm' })).not.toBeInTheDocument();
    await userEvent.type(input, 'Create a ticket');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    await userEvent.click(await screen.findByRole('button', { name: 'Yes, confirm' }));
    expect(await screen.findByText('Done. Ticket #7 was created.')).toBeInTheDocument();
    expect(chatBodies[1]).toEqual({ message: '', sessionId: 's1', confirm: true });
    expect(screen.queryByRole('button', { name: 'Yes, confirm' })).not.toBeInTheDocument();
  });
});
