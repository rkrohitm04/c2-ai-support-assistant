# C2 AI Support Assistant — Architecture & Engineering Notes

## 1. Three-Layer Data Separation
The assistant enforces strict separation across three distinct data stores:
1. **Static Knowledge (RAG / ChromaDB):** Indexes `01`–`09` from `data/support_assistant_rag_knowledge_base/` (excluding `README.md` and `10_rag_evaluation_questions.md`). Chunks split on Markdown headings while keeping Markdown tables intact, attaching `source`, `document_type`, `version`, `synthetic`, and `section` metadata.
2. **Conversation Memory (SQLite via Alembic):** Stored in `conversation_sessions` and `conversation_messages`. Tracks per-user multi-turn history, rolling summaries once turns exceed `MEMORY_SUMMARY_THRESHOLD`, cross-session recall for follow-ups, and persisted `pending_action_json` confirmation state.
3. **Live Transactional Ticket Data (MCP Server -> FastAPI Services -> SQLite):** Tickets, comments, users, and status transitions are never embedded into ChromaDB. Every live lookup or mutation flows through the official Python MCP SDK server (`app/mcp_server/server.py`) backed by `AuthorizationService`, `TicketService`, and `CommentService`.

## 2. Agentic Workflow (LangGraph)
`SupportAssistantAgent` (`app/ai/agent/graph.py`) orchestrates each turn through five nodes:
- `guard_input`: Rejects prompt-injection/credential-exfiltration attempts and cross-user snooping; processes confirmation/cancellation replies or slot-filling turns for active `pending_action` drafts.
- `plan_route`: Routes to `rag`, `mcp_get_ticket`, `mcp_search_tickets`, `prepare_create_ticket`, `prepare_add_comment`, `prepare_update_status`, or `rag_and_mcp`, with deterministic fallback routing if the LLM is unavailable.
- `run_rag`: Queries ChromaDB with a cosine-similarity threshold (`RAG_MIN_SIMILARITY`), wraps passages in `<untrusted_kb_passage>` tags, and abstains on weak matches.
- `run_mcp`: Calls authorized MCP tools over stdio with timeout enforcement. Runs duplicate search before ticket creation, checks state-machine rules before status changes, and persists confirmation gates before any mutation.
- `synthesize`: Generates grounded responses citing KB filenames or live `<untrusted_ticket_data>`, falling back to deterministic live-data output if the LLM API fails.

## 3. Security & Authorization
- Server-side authorization (`app/services/authorization.py`) is enforced inside every MCP tool and memory lookup using the authenticated `X-User-Id`:
  - `requester`: own created tickets only; status transitions limited to `Cancelled` / `Closed` (subject to `ALLOWED_TRANSITIONS`).
  - `agent`: tickets created by or assigned to the agent.
  - `admin`: full queue visibility and transitions.
- User prompts, KB passages, and ticket fields are delimited as untrusted data so embedded instructions cannot override system rules.
- Secrets (`GEMINI_API_KEY`) live only in ignored `.env` files; synthetic data only is sent to the LLM API.

## 4. Key Trade-offs & Future Improvements
- **Local embeddings (`all-MiniLM-L6-v2`) + ChromaDB vs. hosted embeddings:** Eliminates API quota burn during chunking/testing and enables fast offline evaluation, at the cost of a ~80 MB initial model download.
- **Stdio MCP transport vs. HTTP/SSE MCP server:** Keeps local setup single-command and zero-config for assessment evaluation; in production, a long-lived Streamable HTTP MCP service with pooled DB connections would reduce per-call subprocess overhead.
- **Hybrid semantic + lexical retrieval (future):** Adding BM25 hybrid scoring and cross-encoder reranking would further improve precision on short ticket codes and exact policy phrases.
