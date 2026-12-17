# Support Ticket Management System

A full-stack support ticket application with comments, backend-enforced status workflows, search/filter, and CSV export. Built with FastAPI and React; data persists in SQLite across restarts.

**Acting-user context:** The UI selects a seeded user and sends `X-User-Id` on certain API calls. This simulates who is acting — it is **not** authentication.

---

## Quick Start (how to run the project)

All paths are from the repository root. Details for each step are in the sections below.

### First time only

**1. Create `.env`** in the repository root and add your Gemini key
(free key: https://aistudio.google.com/apikey). The key is only needed for the Assistant tab.

```bash
cp .env.example .env
```

Then edit `.env` and set `GEMINI_API_KEY=your-key`.

**2. Set up the backend** (Python 3.10+):

```bash
cd src/backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/alembic upgrade head            # create the database tables
.venv/bin/python -m app.scripts.seed      # add sample users and tickets
.venv/bin/python -m app.assistant.rag     # index the knowledge pack (needs the key)
```

**3. Set up the frontend** (Node 18+):

```bash
cd src/frontend
npm install
```

### Every time: start the two servers

Terminal 1 (backend):

```bash
cd src/backend
.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Terminal 2 (frontend):

```bash
cd src/frontend
npm run dev
```

### Open

| What | URL |
|------|-----|
| App (ticket list) | http://localhost:5173 |
| AI Assistant chat | http://localhost:5173/assistant |
| API docs | http://localhost:8000/docs |

Pick a user in the **Acting as** dropdown (top right), then use the app. In the Assistant
tab try: *"What is your SLA policy?"* or *"Show my recent tickets"*.

### Common mistakes

| Problem | Cause | Fix |
|---------|-------|-----|
| `No module named 'app'` | Command was run outside `src/backend`, or with the system Python | `cd src/backend` and use `.venv/bin/python ...` |
| Assistant says "temporarily unavailable" | `GEMINI_API_KEY` missing, or backend started before `.env` was created | Set the key in `.env`, then restart the backend |
| "Address already in use" | A server is already running on port 8000 or 5173 | Use the running one, or stop it first |
| Empty user dropdown | Backend not running, or seed step skipped | Start the backend; run the seed command |

---

## Architecture

### System diagram

Each box holds a different kind of data, and they are kept separate on purpose:
policies in Chroma, live tickets in SQLite, chat history in its own tables.

```mermaid
flowchart TB
    User["User in browser"]

    subgraph FE["Frontend: React + Vite, port 5173"]
        Pages["Ticket pages"]
        Chat["Assistant chat page"]
    end

    subgraph BE["Backend: FastAPI, port 8000"]
        TicketAPI["Ticket REST API"]
        ChatAPI["Chat API: POST /api/assistant/chat"]
        Agent["Agent: LangGraph workflow"]
        RAG["RAG search: top 4 passages, cut-off 0.62"]
        Memory["Conversation memory: messages + summary"]
        Client["MCP client: official mcp SDK"]
    end

    subgraph MCPBox["MCP server support-tickets: our own, stdio, one process per user"]
        Tools["5 ticket tools"]
        Policy["Access check + status rules"]
    end

    Gemini["Gemini API: gemini-3.5-flash-lite for chat, gemini-embedding-001 for embeddings"]
    Chroma[("Chroma: knowledge pack vectors")]
    Tickets[("SQLite: users, tickets, comments")]
    ChatDB[("SQLite: chat sessions and messages")]

    User --> Pages
    User --> Chat
    Pages -->|"X-User-Id"| TicketAPI
    Chat -->|"X-User-Id"| ChatAPI
    TicketAPI --> Tickets
    ChatAPI --> Agent
    Agent <-->|"prompt, tool choice"| Gemini
    Agent --> RAG
    Agent --> Memory
    Agent --> Client
    RAG -->|"embed the question"| Gemini
    RAG --> Chroma
    Memory --> ChatDB
    Client -->|"stdio"| Tools
    Tools --> Policy
    Policy --> Tickets
```

| Part | Technology | Job | Example |
|------|------------|-----|---------|
| LLM | Gemini `gemini-3.5-flash-lite` (Google AI Studio key) | Understands the message, picks the next step | Any message |
| Embeddings | Gemini `gemini-embedding-001` | Turns text into numbers for searching | Indexing and every policy question |
| RAG | Chroma vector store in `data/chroma` | Answers from the static knowledge pack | "What is the SLA policy?" |
| MCP server | Official Python `mcp` SDK, server name `support-tickets`, stdio transport | Reads and changes live tickets, checks access | "What is the status of ticket #8?" |
| Memory | SQLite tables `chat_sessions`, `chat_messages` | Remembers this chat and earlier chats | "Any update on my refund?" |
| Agent | LangGraph | Decides which of the above a message needs | Policy question goes to RAG, ticket question goes to a tool |

The MCP server is written in this project (`src/backend/app/assistant/mcp_server.py`); it is not a third-party server. Its tools:

| Tool | Type | Example request |
|------|------|-----------------|
| `get_ticket_details(ticket_id)` | Read | "Status of ticket #8?" |
| `search_tickets(query, status, created_by_me)` | Read | "Show my recent tickets" |
| `create_ticket(title, description, priority)` | Write, needs confirmation | "Create a ticket for a login error" |
| `add_ticket_comment(ticket_id, comment)` | Write, needs confirmation | "Add a comment to #8" |
| `update_ticket_status(ticket_id, status)` | Write, needs confirmation | "Cancel ticket #10" |

The agent also has one local tool, `search_knowledge_base(query)`, which is the RAG search (not part of the MCP server).

### Query sequence: who talks to whom

Example: Alice asks "What is the status of ticket #8?"

```mermaid
sequenceDiagram
    actor U as User (Alice)
    participant FE as React chat page
    participant API as FastAPI chat API
    participant AG as LangGraph agent
    participant LLM as Gemini
    participant MCP as MCP server (stdio)
    participant DB as SQLite

    U->>FE: Types the question
    FE->>API: POST /api/assistant/chat with X-User-Id = 1
    API->>DB: Load Alice and her chat memory
    API->>MCP: Start server with MCP_ACTING_USER_ID = 1
    API->>AG: Run the workflow
    AG->>LLM: System prompt + memory + question + tool list
    LLM-->>AG: Call get_ticket_details(8)
    AG->>MCP: get_ticket_details(8)
    MCP->>DB: Is Alice allowed? Read ticket 8
    DB-->>MCP: Ticket row
    MCP-->>AG: Open, High, assigned to Bob
    AG->>LLM: Here is the tool result
    LLM-->>AG: Final answer text
    AG-->>API: Reply + tools used
    API->>DB: Save question and reply to chat memory
    API-->>FE: Reply JSON
    FE-->>U: Shows the answer
```

For a policy question the middle part changes: Gemini calls `search_knowledge_base`, the backend embeds the question with Gemini, Chroma returns the best passages, and Gemini answers from them.

For a change (create, comment, status) there are two rounds:

```mermaid
sequenceDiagram
    actor U as User
    participant AG as LangGraph agent
    participant LLM as Gemini
    participant MCP as MCP server
    participant DB as SQLite

    U->>AG: Create a ticket, login shows error 500, High
    AG->>LLM: Message + tool list
    LLM-->>AG: Call create_ticket(title, description, priority)
    AG->>MCP: create_ticket without the confirmed flag
    MCP-->>AG: Preview + possible duplicates, nothing saved
    AG-->>U: Please confirm (fixed text written by code)
    U->>AG: yes
    AG->>MCP: create_ticket with confirmed = true (Gemini is not involved)
    MCP->>DB: Insert the ticket
    MCP-->>AG: Created, ticket id 7
    AG-->>U: Done. Ticket 7 was created
```

### Chat flow: what happens to one message

```mermaid
flowchart TD
    Start(["User sends a message"]) --> Who["Backend reads X-User-Id and loads the user"]
    Who --> Load["Load memory: recent messages, summary, notes from earlier chats"]
    Load --> Spawn["Start the MCP server locked to this user"]
    Spawn --> Pending{"Is a change waiting for confirmation?"}

    Pending -->|"Yes, user said yes"| Execute["Code runs the tool with confirmed = true"]
    Pending -->|"Yes, user said no"| Cancel["Reply: cancelled, nothing changed"]
    Pending -->|"No, or user said something else"| LLM["Gemini reads the message and decides"]

    LLM -->|"Needs a policy answer"| KB["search_knowledge_base"]
    LLM -->|"Needs ticket data"| Read["get_ticket_details or search_tickets"]
    LLM -->|"Wants to change a ticket"| Write["create_ticket, add_ticket_comment or update_ticket_status"]
    LLM -->|"Missing details"| Ask["Reply: asks the user a question"]
    LLM -->|"Has enough to answer"| Answer["Reply: final answer"]

    KB --> Score{"Any passage above the similarity cut-off?"}
    Score -->|"Yes"| Passages["Return passages and source file"]
    Score -->|"No"| NotFound["Return found = false"]
    Passages --> LLM
    NotFound --> LLM

    Read --> Access{"Is this user allowed to see the ticket?"}
    Access -->|"Yes"| Live["Return live data from the database"]
    Access -->|"No"| Denied["Return not accessible"]
    Live --> LLM
    Denied --> LLM

    Write --> Valid{"Access, input and status rules OK?"}
    Valid -->|"No"| Rejected["Return the error, nothing saved"]
    Rejected --> LLM
    Valid -->|"Yes"| Preview["Preview only, nothing saved yet"]
    Preview --> Card["Reply: please confirm, with summary and possible duplicates"]

    Execute --> Result{"Did the tool confirm success?"}
    Result -->|"Yes"| Done["Reply: Done, built from the tool result"]
    Result -->|"No"| Failed["Reply: could not complete, nothing claimed"]

    Cancel --> Save
    Ask --> Save
    Answer --> Save
    Card --> Save
    Done --> Save
    Failed --> Save
    Save["Save the reply to memory, summarise old messages if the chat is long"] --> End(["Reply shown to the user"])
```

Three rules this flow guarantees:

1. **The model never picks the user.** The MCP server is started for one user, so asking for someone else's ticket returns "not accessible".
2. **The model never saves a change by itself.** It can only produce a preview; code sends the real change after the user says yes.
3. **"Done" is never invented.** That reply is built from the tool result, so if the tool fails, the user is told it failed.

Gemini can loop through the tool steps up to 6 times in one message (for example: search tickets, then read one of them). If Gemini itself is unreachable, the reply is "temporarily unavailable, nothing was changed".

---

## Features (Core — implemented)

| Area | Capabilities |
|------|----------------|
| **Tickets** | Create, list, detail, update title/description/priority/assignee |
| **Status workflow** | Backend state machine: Open → In Progress/Cancelled → Resolved/Cancelled → Closed |
| **Comments** | Add comments on ticket detail; author and timestamp recorded |
| **Search & filter** | Keyword search, filter by status, priority, assignee, unassigned; pagination |
| **CSV export** | Download tickets **created by** the acting user |
| **Acting user** | Seeded user selector with `localStorage` persistence |
| **Validation** | Backend Pydantic validation + frontend required-field checks and API error display |

---

## Technology Stack

| Layer | Technology |
|-------|------------|
| Frontend | React 18, TypeScript, Vite 5, React Router 6 |
| Frontend tests | Vitest, React Testing Library, jsdom |
| Backend | FastAPI, Pydantic v2, SQLAlchemy 2 |
| Migrations | Alembic |
| Database | SQLite (`data/tickets.db`, gitignored) |
| Backend tests | Pytest, FastAPI TestClient |

---

## Prerequisites

- **Python** 3.10+ (verified with 3.10.14)
- **Node.js** 18+ and npm
- **Git**

---

## Environment Setup

Optional root `.env` (copy from `.env.example`):

```bash
cp .env.example .env
```

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | `sqlite:///.../data/tickets.db` | SQLite path |
| `CORS_ORIGINS` | `http://localhost:5173` | Allowed frontend origin |
| `VITE_API_BASE_URL` | `http://localhost:8000` | Frontend API base (set in frontend `.env` if needed) |

---

## Backend Setup

```bash
cd src/backend
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Migration command

From `src/backend` with venv active:

```bash
alembic upgrade head
```

Creates `data/tickets.db` at repository root (via config path resolution).

### Seed command

```bash
python -m app.scripts.seed
```

Idempotent — safe to run multiple times. Seeds 4 users and sample tickets/comments from `database/seed-data/`.

### Run backend

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Health: http://localhost:8000/health  
- OpenAPI docs: http://localhost:8000/docs  

---

## AI Support Assistant (C2)

A chatbot at **http://localhost:5173/assistant** that answers policy questions from the
knowledge pack (RAG), reads and changes tickets through an MCP server, remembers
earlier chats, and asks before changing anything. Design notes: [ai-assistant-notes.md](ai-assistant-notes.md).

### Setup (once)

1. Create a free key at https://aistudio.google.com/apikey
2. Copy `.env.example` to `.env` in the repository root and set `GEMINI_API_KEY=...` (never commit `.env`).
3. From `src/backend` with venv active:

```bash
pip install -r requirements.txt
alembic upgrade head              # adds chat_sessions / chat_messages
python -m app.scripts.seed
python -m app.assistant.rag       # embeds the knowledge pack into data/chroma (one-time)
```

Then start backend and frontend as usual and open the **Assistant** tab.

### Try the 12 assessment scenarios with the real model

```bash
python -m app.scripts.assistant_demo     # backend must be running
```

### Tests (no API key needed, no API calls)

```bash
pytest ../../tests/assistant -q
```

| Setting (.env) | Default | Meaning |
|----------------|---------|---------|
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Chat model |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001` | Embedding model |
| `RAG_MIN_SCORE` | `0.62` | Below this similarity a passage is treated as "not found" |
| `RAG_TOP_K` | `4` | Passages given to the model |

---

## Frontend Setup

```bash
cd src/frontend
npm install          # or npm ci for clean install
npm run dev
```

Open http://localhost:5173 — **backend must be running on port 8000**.

---

## Test Commands

**Backend** (from repository root, venv active):

```bash
cd src/backend && source .venv/bin/activate
pytest ../../tests -v
```

68 tests; isolated SQLite per test (`tmp_path/pytest_tickets.db`) — never uses production `data/tickets.db`.

**Frontend:**

```bash
cd src/frontend
npm test
```

25 tests (Vitest).

---

## Build Command

```bash
cd src/frontend
npm run build
```

Runs `tsc --noEmit` then `vite build` → output in `src/frontend/dist/` (gitignored).

---

## State Machine Rules

Enforced in `src/backend/app/services/status_machine.py`. Invalid transitions return **HTTP 409** `INVALID_STATUS_TRANSITION`.

| Current status | Allowed transitions |
|----------------|---------------------|
| **Open** | In Progress, Cancelled |
| **In Progress** | Resolved, Cancelled |
| **Resolved** | Closed |
| **Closed** | *(none — terminal)* |
| **Cancelled** | *(none — terminal)* |

Status is changed only via `PATCH /api/tickets/{id}/status`, not the general ticket update endpoint. The UI renders buttons from `allowedStatusTransitions` returned by the API.

---

## Search and Filter Behavior

**API query parameters** (`GET /api/tickets`):

| Parameter | Description |
|-----------|-------------|
| `q` | Case-insensitive search in title and description |
| `status` | Exact status match |
| `priority` | Exact priority match |
| `assignedTo` | Assignee user ID |
| `unassigned` | `true` — only unassigned tickets |
| `page` | Page number (default 1) |
| `pageSize` | Page size (default 20, max 100) |

Filters combine with **AND** logic. Frontend applies filters on **Apply filters** click (`TicketFilters` → `TicketListPage`).

---

## Current-User Selector

| Aspect | Detail |
|--------|--------|
| Component | `ActingUserSelector` in app header |
| Data source | `GET /api/users` |
| Persistence | `localStorage` key `actingUserId` |
| Header sent | `X-User-Id: <id>` on ticket create, comment create, CSV export |
| Disclaimer | Visible in `AppLayout` — not authentication |

---

## CSV Export

1. Select acting user in header.
2. On ticket list page, click **Export My Tickets (CSV)**.
3. Browser downloads CSV for tickets where `createdBy` equals the acting user (not assigned tickets).

API: `GET /api/tickets/export.csv` with `X-User-Id` header. Formula-injection prefixes sanitized in `csv_export.py`.

---

## API Endpoints

| Method | Path | X-User-Id required |
|--------|------|-------------------|
| GET | `/health` | No |
| GET | `/api/users` | No |
| POST | `/api/tickets` | **Yes** |
| GET | `/api/tickets` | No |
| GET | `/api/tickets/export.csv` | **Yes** |
| GET | `/api/tickets/{ticketId}` | No |
| PATCH | `/api/tickets/{ticketId}` | No |
| PATCH | `/api/tickets/{ticketId}/status` | No |
| POST | `/api/tickets/{ticketId}/comments` | **Yes** |

Full specification: [api-contract.md](./api-contract.md)

---

## Project Structure

```
├── README.md                    # This file
├── acceptance-criteria.md       # Core acceptance checklist
├── compliance-checklist.md      # Requirement → file mapping
├── api-contract.md              # REST API spec
├── data-model.md                # Database schema
├── design-notes.md              # Architecture
├── ui-flow.md                   # Frontend flows
├── test-strategy.md             # Testing approach
├── test-results.md              # Latest verified test runs
├── requirements-analysis.md     # Functional requirements
├── implementation-plan.md       # Milestones
├── candidate-info.md            # Submission form (fill before submit)
├── tool-workflow.md             # AI-assisted workflow
├── reflection.md                # Post-project reflection
├── pr-description.md            # PR template (filled)
├── final-ai-usage-summary.md    # AI session log
├── ai-prompts/                  # Phase prompt templates + session logs
├── artifacts/prompt-history/    # Detailed prompt history
├── database/seed-data/          # users.json, sample_data.json
├── data/                        # SQLite DB (gitignored)
├── src/backend/                 # FastAPI application
│   ├── app/api/                 # Route handlers
│   ├── app/services/            # Business logic + state machine
│   ├── app/models/              # SQLAlchemy models
│   ├── app/schemas/             # Pydantic schemas
│   ├── alembic/versions/        # Migrations
│   └── app/scripts/seed.py      # Seed script
├── src/frontend/src/            # React application
│   ├── api/                     # API client
│   ├── components/              # UI components
│   ├── context/                 # ActingUserContext
│   └── pages/                   # Route pages
└── tests/                       # Pytest (backend + integration)
```

---

## Troubleshooting

| Problem | Likely cause | Fix |
|---------|--------------|-----|
| Blank page at localhost:5173 | Frontend not running | `cd src/frontend && npm run dev` |
| "Unable to reach server" in UI | Backend not running | Start uvicorn on port 8000 |
| Empty user selector | Backend down or seed not run | Start backend; run `python -m app.scripts.seed` |
| CORS errors | Wrong origin | Ensure frontend on `localhost:5173`; check `CORS_ORIGINS` |
| `ModuleNotFoundError: app` | Wrong directory for pytest | Run from `src/backend` with venv, or `pytest tests` from root |
| Migration errors on fresh clone | No `data/` dir | `alembic upgrade head` creates DB via config |

**Both servers required:** UI at :5173, API at :8000.

---

## Known Limitations (Core)

- No real authentication or role-based permissions
- `X-User-Id` is client-controlled (demo only)
- SQLite single-file DB (not production-scale)
- No CI/CD pipeline in repo
- No Docker Compose one-command start
- List fetch has no request-abort guard (rare stale-data race)
- `TicketCreatePage` has no dedicated page-level RTL test (create flow covered by `TicketForm.test.tsx`)

---

## Stretch Features Not Implemented

| ID | Feature |
|----|---------|
| ST-02 | Role-based permissions (Agent vs Admin enforcement) |
| ST-03 | Assignment notifications |
| ST-04 | Optimistic locking / version field |
| ST-05 | Dark mode |
| ST-06 | Docker Compose dev environment |
| ST-07 | GitHub Actions CI |
| ST-08 | Custom Swagger branding |
| ST-09 | Audit log / ticket history |
| ST-10 | Reopen closed tickets |

**Note:** Pagination (formerly listed as ST-01) **is implemented** in Core API and UI.

---

## Implementation Status

| Component | Status | Verified |
|-----------|--------|----------|
| Backend API | Complete | 68 pytest tests |
| Database + migrations | Complete | `alembic upgrade head` |
| Seed script | Complete | Idempotent double-seed |
| Frontend UI | Complete | Manual + 25 Vitest tests |
| Production build | Pass | `npm run build` |
| Core quality review | Complete | See `code-review-notes.md` |

---

## Documentation Index

| Document | Purpose |
|----------|---------|
| [compliance-checklist.md](./compliance-checklist.md) | Mandatory requirement mapping |
| [acceptance-criteria.md](./acceptance-criteria.md) | Core sign-off criteria |
| [test-results.md](./test-results.md) | Latest test run output |
| [code-review-notes.md](./code-review-notes.md) | Senior review findings |
| [reflection.md](./reflection.md) | Candidate reflection |
| [final-ai-usage-summary.md](./final-ai-usage-summary.md) | AI usage log |

---

## License / Submission

See [candidate-info.md](./candidate-info.md) — replace placeholders before submission.
