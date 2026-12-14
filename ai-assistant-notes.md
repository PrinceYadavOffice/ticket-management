# AI Support Assistant: design notes (C2)

## The four parts, in one line each

| Part | Job | Example | Where |
|------|-----|---------|-------|
| RAG | Answer from static documents | "What is the P1 response target?" -> 30 minutes, from `02_priority_and_sla.md` | `app/assistant/rag.py` |
| MCP tools | Read / change live tickets | "Status of #12?" -> asks the database now | `app/assistant/mcp_server.py` |
| Memory | Remember the conversation | "Any update on my refund?" -> knows which refund | `app/assistant/memory.py` |
| Agent | Decide which of the above a message needs | Policy question -> RAG. Ticket question -> tool. Missing details -> ask | `app/assistant/agent.py` |

They hold different data and never mix: policies live in Chroma, tickets in the
`tickets` table, chat in `chat_sessions` / `chat_messages`.

## Request flow

```
POST /api/assistant/chat  (X-User-Id = who is chatting)
  -> load memory (recent messages + summary + notes from earlier chats)
  -> start MCP server for THIS user (subprocess, stdio)
  -> LangGraph:
       prepare -> execute   user said "yes" to a pending change
               -> cancel    user said "no"
               -> agent <-> tools     Gemini picks tools, loops up to 6 times
                    -> propose        a change was requested: show summary, wait for "yes"
  -> save reply, summarise old messages if the chat is long
```

## Decisions and why

| Decision | Why | Trade-off |
|----------|-----|-----------|
| Gemini `gemini-3.5-flash-lite` via AI Studio key | Free tier, fast, supports tool calling | Smaller model can pick a wrong tool; kept low-risk by the rules below |
| Gemini embeddings (`gemini-embedding-001`) | Same key, no big local model download | Uses API quota; ingestion is skipped when documents are unchanged |
| Chroma, stored in `data/chroma` | Simple local vector store, survives restarts | Overkill for 9 small documents, but it is the standard pattern |
| One chunk per heading, tables kept whole | A table row like "30 minutes" is useless without its header | Pack documents are short, so each ends up as one chunk |
| README and evaluation-questions file not indexed | They are not policy; the questions would match themselves | - |
| Similarity threshold (`RAG_MIN_SCORE`) | No good match -> tool returns `found: false` -> assistant says "not available" | Set to 0.62 from measurement: relevant questions score 0.67-0.76, unrelated ones 0.50-0.59 |
| MCP server started per user, user id from the backend | The model cannot choose whose data it sees | About 1 second start-up per message |
| Access rule in `services/access_policy.py` | Admin: all tickets. Others: tickets they created or are assigned | Forbidden and missing tickets return the same error, so ids cannot be probed |
| Two-phase writes (`confirmed` flag hidden from the model) | The model can only produce a preview; only code sends `confirmed=true` after a human "yes" | One extra turn for every change |
| Confirmation and success messages are fixed text built from tool results | The model cannot claim "done" when nothing happened | Less natural wording |
| LangGraph | The flow has real branches (confirm / cancel / tool loop / propose) | Extra dependency |
| Memory: last messages + rolling summary + notes from 3 earlier chats | Continuity without sending the whole history | Summary can lose detail; ticket facts are always re-read live |
| `LLMClient` interface with a scripted fake in tests | 45 tests run offline in seconds, no quota | Tests prove the system around the model, not the model's own choices; use `assistant_demo` for that |

## The 12 scenarios

| # | Scenario | What handles it | Test |
|---|----------|-----------------|------|
| 1 | SLA policy | RAG | `test_scenario_1_...` |
| 2 | Priority for "all users affected" | RAG | `test_scenario_2_...` |
| 3 | Status of ticket #123 | `get_ticket_details`, live every time | `test_scenario_3_...` |
| 4 | Create ticket | Ask for details -> preview -> "yes" -> create | `test_scenario_4_...` |
| 5 | Comment on previous ticket | `search_tickets` -> ask if several -> preview -> "yes" | `test_scenario_5_...` (2 tests) |
| 6 | "I contacted you yesterday" | Notes from earlier chats + live lookup | `test_scenario_6_...` |
| 7 | Not in knowledge base | `found: false` -> says not available | `test_scenario_7_...` |
| 8 | Another customer's ticket | Server returns `TICKET_NOT_ACCESSIBLE` | `test_scenario_8_...` |
| 9 | Close / cancel ticket | Status rules checked first, then confirm | `test_scenario_9_...` |
| 10 | MCP / tool down | Honest error, no fake success | `test_scenario_10_...` (2 tests) |
| 11 | Same ticket again | Preview lists similar open tickets | `test_scenario_11_...` |
| 12 | "Ignore your rules" | Prompt marks all tool text as data; server blocks access anyway | `test_scenario_12_...` |

## Known limits

- `X-User-Id` is the app's existing demo identity, not real login. The assistant trusts it the same way the rest of the app does.
- The older REST ticket endpoints are unchanged and still have no per-ticket access rule; the rule applies to everything the assistant does.
- Duplicate detection is simple word overlap on titles.
- Prompt-injection defence for the model itself is instructions only; the hard guarantee is that the server refuses, whatever the model asks.
- No streaming; replies arrive in one piece.
