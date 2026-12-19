"""LangGraph orchestration for RAG, MCP tools, memory, and confirmation gates."""

from __future__ import annotations

import json
import logging
from typing import Any, cast

from langgraph.graph import END, START, StateGraph

from app.ai.agent.actions import (
    execute_confirmed_action,
    prepare_add_comment,
    prepare_create_ticket,
    prepare_update_status,
)
from app.ai.agent.prompts import (
    ASSISTANT_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    SUMMARIZER_SYSTEM_PROMPT,
    detect_prompt_injection,
    is_other_user_request,
    parse_confirmation_reply,
)
from app.ai.agent.routing import (
    extract_search_keywords,
    extract_ticket_id,
    heuristic_plan,
    merge_comment_fields,
    merge_create_fields,
    normalize_priority,
    normalize_status,
)
from app.ai.agent.state import AssistantState
from app.ai.llm import LLMClientProtocol
from app.ai.mcp_client import TicketMCPClientProtocol
from app.ai.rag.retriever import RAGRetriever
from app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)


class SupportAssistantAgent:
    """Compiled LangGraph agent coordinating RAG, MCP tools, and memory."""

    def __init__(
        self,
        *,
        llm: LLMClientProtocol,
        retriever: RAGRetriever,
        mcp_client: TicketMCPClientProtocol,
    ) -> None:
        self._llm = llm
        self._retriever = retriever
        self._mcp = mcp_client
        self._graph = self._build_graph()

    def _build_graph(self) -> Any:
        builder: Any = StateGraph(AssistantState)
        builder.add_node("guard_input", self._guard_input_node)
        builder.add_node("plan_route", self._plan_route_node)
        builder.add_node("run_rag", self._run_rag_node)
        builder.add_node("run_mcp", self._run_mcp_node)
        builder.add_node("synthesize", self._synthesize_node)

        builder.add_edge(START, "guard_input")
        builder.add_conditional_edges(
            "guard_input",
            self._after_guard,
            {
                "synthesize": "synthesize",
                "run_mcp": "run_mcp",
                "plan_route": "plan_route",
            },
        )
        builder.add_conditional_edges(
            "plan_route",
            self._after_plan,
            {
                "run_rag": "run_rag",
                "run_mcp": "run_mcp",
                "synthesize": "synthesize",
            },
        )
        builder.add_conditional_edges(
            "run_rag",
            self._after_rag,
            {"run_mcp": "run_mcp", "synthesize": "synthesize"},
        )
        builder.add_edge("run_mcp", "synthesize")
        builder.add_edge("synthesize", END)
        return builder.compile()

    async def invoke(self, state: AssistantState) -> AssistantState:
        """Run one conversational turn through the LangGraph workflow."""
        result = await self._graph.ainvoke(state)
        return cast(AssistantState, result)

    async def summarize_history(
        self,
        existing_summary: str,
        older_messages: list[dict[str, str]],
    ) -> str:
        """Summarize older messages for rolling conversation memory."""
        transcript = "\n".join(
            f"{m['role']}: {m['content'][:300]}" for m in older_messages
        )
        prompt = (
            f"Existing summary:\n{existing_summary or '(none)'}\n\n"
            f"Additional messages to fold in:\n{transcript}"
        )
        try:
            return await self._llm.complete(
                system_instruction=SUMMARIZER_SYSTEM_PROMPT,
                prompt=prompt,
                temperature=0.1,
            )
        except ServiceUnavailableError:
            snippets = [f"- {m['role']}: {m['content'][:100]}" for m in older_messages]
            base = f"{existing_summary}\n" if existing_summary else ""
            return (base + "\n".join(snippets[-5:])).strip()

    async def _guard_input_node(self, state: AssistantState) -> AssistantState:
        message = state["user_message"]
        injection_reason = detect_prompt_injection(message)
        if injection_reason is not None:
            return {
                "route": "refuse",
                "blocked_reason": injection_reason,
                "direct_reply": injection_reason,
            }

        if is_other_user_request(message) and extract_ticket_id(message) is None:
            return {
                "route": "refuse",
                "blocked_reason": "UNAUTHORIZED_CROSS_USER_REQUEST",
                "direct_reply": (
                    "Access denied: I cannot display another customer's private "
                    "ticket details. Authorization is enforced on the server, "
                    "and you can only access tickets you are permitted to view."
                ),
            }

        pending = state.get("pending_action")
        if pending:
            decision = parse_confirmation_reply(message)
            if decision == "confirm":
                return {
                    "route": "execute_confirmed",
                    "plan": dict(pending),
                    "new_pending_action": None,
                    "pending_action_changed": True,
                }
            if decision == "reject":
                return {
                    "route": "cancelled_confirmation",
                    "new_pending_action": None,
                    "pending_action_changed": True,
                    "direct_reply": (
                        "Understood — I have cancelled that pending action "
                        "and made no changes to your tickets."
                    ),
                }
            if pending.get("type") == "collect_create_ticket":
                return {
                    "route": "prepare_create_ticket",
                    "plan": merge_create_fields(pending, message),
                }
            if pending.get("type") == "collect_add_comment":
                return {
                    "route": "prepare_add_comment",
                    "plan": merge_comment_fields(pending, message),
                }

        return {}

    @staticmethod
    def _after_guard(state: AssistantState) -> str:
        if state.get("direct_reply"):
            return "synthesize"
        if state.get("route") in {
            "execute_confirmed",
            "prepare_create_ticket",
            "prepare_add_comment",
        }:
            return "run_mcp"
        return "plan_route"

    async def _plan_route_node(self, state: AssistantState) -> AssistantState:
        message = state["user_message"]
        history = state.get("recent_history", [])
        summary = state.get("session_summary", "")
        cross = state.get("cross_session_context", "")

        history_text = "\n".join(
            f"{m['role']}: {m['content'][:250]}" for m in history[-6:]
        )
        planner_prompt = (
            f"Session summary:\n{summary or '(none)'}\n\n"
            f"Prior sessions context:\n{cross or '(none)'}\n\n"
            f"Recent turns:\n{history_text or '(none)'}\n\n"
            f"<untrusted_user_input>\n{message}\n</untrusted_user_input>"
        )

        heuristic = heuristic_plan(message, history, summary, cross)
        degraded = False
        plan: dict[str, Any] = {}
        try:
            plan = await self._llm.complete_json(
                system_instruction=PLANNER_SYSTEM_PROMPT,
                prompt=planner_prompt,
                temperature=0.0,
            )
        except ServiceUnavailableError:
            degraded = True
            plan = heuristic

        if not plan or not isinstance(plan.get("route"), str):
            plan = heuristic

        explicit_id = extract_ticket_id(message)
        route = str(plan.get("route", "rag"))
        if explicit_id is not None and route == "rag":
            route = "mcp_get_ticket"
            plan["ticket_id"] = explicit_id
        if explicit_id is not None and not plan.get("ticket_id"):
            plan["ticket_id"] = explicit_id

        if route == "rag" and heuristic.get("route") == "mcp_search_tickets":
            route = "mcp_search_tickets"
            plan["search_query"] = (
                plan.get("search_query") or heuristic.get("search_query") or ""
            )

        if plan.get("priority"):
            plan["priority"] = normalize_priority(plan.get("priority"))
        if plan.get("target_status"):
            plan["target_status"] = normalize_status(plan.get("target_status"))

        plan["route"] = route
        return {"route": route, "plan": plan, "degraded": degraded}

    @staticmethod
    def _after_plan(state: AssistantState) -> str:
        route = state.get("route", "rag")
        if route in {"rag", "rag_and_mcp"}:
            return "run_rag"
        if route in {
            "mcp_get_ticket",
            "mcp_search_tickets",
            "prepare_create_ticket",
            "prepare_add_comment",
            "prepare_update_status",
            "execute_confirmed",
        }:
            return "run_mcp"
        return "synthesize"

    async def _run_rag_node(self, state: AssistantState) -> AssistantState:
        try:
            result = self._retriever.retrieve(state["user_message"])
        except ServiceUnavailableError as exc:
            return {
                "rag_context": "",
                "rag_sources": [],
                "rag_sufficient": False,
                "rag_error": exc.detail,
                "degraded": True,
            }
        return {
            "rag_context": result.formatted_context,
            "rag_sources": result.sources,
            "rag_sufficient": result.sufficient,
            "rag_error": None,
        }

    @staticmethod
    def _after_rag(state: AssistantState) -> str:
        return "run_mcp" if state.get("route") == "rag_and_mcp" else "synthesize"

    async def _run_mcp_node(self, state: AssistantState) -> AssistantState:
        route = state.get("route", "")
        plan = dict(state.get("plan", {}))
        user_id = state["user_id"]
        tools_used = list(state.get("tools_used", []))
        mcp_results = list(state.get("mcp_results", []))

        try:
            if route == "execute_confirmed":
                return await execute_confirmed_action(
                    self._mcp, plan, user_id, tools_used, mcp_results
                )
            if route == "mcp_get_ticket" or (
                route == "rag_and_mcp" and plan.get("ticket_id")
            ):
                tid = plan.get("ticket_id")
                if not isinstance(tid, int):
                    return {
                        "direct_reply": (
                            "Please share the ticket ID (for example, #123) "
                            "so I can look up its current details."
                        )
                    }
                res = await self._mcp.call_tool(
                    "get_ticket_details",
                    {"ticket_id": tid, "user_id": user_id},
                )
                tools_used.append("get_ticket_details")
                mcp_results.append({"tool": "get_ticket_details", "result": res})
                return {"tools_used": tools_used, "mcp_results": mcp_results}

            if route in {"mcp_search_tickets", "rag_and_mcp"}:
                tid = plan.get("ticket_id")
                if isinstance(tid, int):
                    res = await self._mcp.call_tool(
                        "get_ticket_details",
                        {"ticket_id": tid, "user_id": user_id},
                    )
                    tools_used.append("get_ticket_details")
                    mcp_results.append({"tool": "get_ticket_details", "result": res})
                    return {"tools_used": tools_used, "mcp_results": mcp_results}

                query = str(
                    plan.get("search_query")
                    or extract_search_keywords(state["user_message"])
                    or extract_search_keywords(state.get("cross_session_context", ""))
                    or ""
                )
                res = await self._mcp.call_tool(
                    "search_tickets",
                    {"query": query, "user_id": user_id, "limit": 5},
                )
                tools_used.append("search_tickets")
                mcp_results.append({"tool": "search_tickets", "result": res})
                return {"tools_used": tools_used, "mcp_results": mcp_results}

            if route == "prepare_create_ticket":
                return await prepare_create_ticket(
                    self._mcp, plan, user_id, tools_used, mcp_results
                )
            if route == "prepare_add_comment":
                return await prepare_add_comment(
                    self._mcp, state, plan, user_id, tools_used, mcp_results
                )
            if route == "prepare_update_status":
                return await prepare_update_status(
                    self._mcp, state, plan, user_id, tools_used, mcp_results
                )
        except ServiceUnavailableError as exc:
            return {
                "tools_used": tools_used,
                "mcp_results": mcp_results,
                "mcp_error": exc.detail,
                "degraded": True,
                "direct_reply": (
                    "I could not complete the ticket operation because the "
                    f"application tool service is unavailable ({exc.detail}). "
                    "No ticket change has been confirmed."
                ),
            }

        return {"tools_used": tools_used, "mcp_results": mcp_results}

    async def _synthesize_node(self, state: AssistantState) -> AssistantState:
        direct = state.get("direct_reply")
        if direct:
            return {"final_reply": direct}

        route = state.get("route", "rag")
        if state.get("rag_error") and not state.get("mcp_results"):
            return {
                "final_reply": (
                    "I could not search the knowledge base right now "
                    f"({state['rag_error']}). Please try again shortly."
                )
            }

        if route == "rag" and not state.get("rag_sufficient", False):
            return {
                "final_reply": (
                    "I could not find information about that in the support "
                    "knowledge base. Please check with a support administrator "
                    "or rephrase your question about our documented policies."
                )
            }

        mcp_results = state.get("mcp_results", [])
        if mcp_results and len(mcp_results) == 1 and not state.get("rag_context"):
            first: Any = mcp_results[0].get("result", {})
            if isinstance(first, dict) and first.get("ok") is False:
                err = first.get("error", "Unable to retrieve ticket details.")
                return {"final_reply": str(err)}

        history_text = "\n".join(
            f"{m['role']}: {m['content'][:250]}"
            for m in state.get("recent_history", [])[-6:]
        )
        if mcp_results:
            dump = json.dumps(mcp_results, indent=2)
            mcp_blob = f"<untrusted_ticket_data>\n{dump}\n</untrusted_ticket_data>"
        else:
            mcp_blob = "(no live ticket tool called)"
        rag_blob = state.get("rag_context") or "(no KB passages retrieved)"
        summary = state.get("session_summary") or "(none)"
        cross = state.get("cross_session_context") or "(none)"

        prompt = (
            f"Session summary:\n{summary}\n\n"
            f"Prior sessions context:\n{cross}\n\n"
            f"Recent conversation:\n{history_text or '(none)'}\n\n"
            f"Retrieved knowledge base passages:\n{rag_blob}\n\n"
            f"Live MCP tool results:\n{mcp_blob}\n\n"
            f"<untrusted_user_input>\n{state['user_message']}\n"
            "</untrusted_user_input>"
        )

        try:
            reply = await self._llm.complete(
                system_instruction=ASSISTANT_SYSTEM_PROMPT,
                prompt=prompt,
                temperature=0.2,
            )
            sources = state.get("rag_sources", [])
            if sources and not any(src in reply for src in sources):
                reply = f"{reply}\n\nSources: {', '.join(sources)}"
            return {"final_reply": reply}
        except ServiceUnavailableError:
            return {
                "degraded": True,
                "final_reply": self._deterministic_fallback_reply(state),
            }

    @staticmethod
    def _deterministic_fallback_reply(state: AssistantState) -> str:
        """Return grounded output if the LLM API is unavailable."""
        mcp_results = state.get("mcp_results", [])
        if mcp_results:
            parts: list[str] = [
                "The AI language model is temporarily unavailable, "
                "but here is the live ticket data from the application:"
            ]
            for entry in mcp_results:
                res = entry.get("result", {})
                if res.get("ticket"):
                    t = res["ticket"]
                    parts.append(
                        f"- Ticket #{t['id']} [{t['status']} | "
                        f"{t['priority']}]: {t['title']}"
                    )
                elif res.get("tickets"):
                    for t in res["tickets"][:5]:
                        parts.append(
                            f"- Ticket #{t['id']} [{t['status']} | "
                            f"{t['priority']}]: {t['title']}"
                        )
                elif res.get("ok") is False:
                    parts.append(f"- {res.get('error')}")
            return "\n".join(parts)

        if state.get("rag_sufficient") and state.get("rag_sources"):
            sources = ", ".join(state["rag_sources"])
            return (
                "The AI language model is temporarily unavailable, so I cannot "
                "summarize the policy right now. Relevant knowledge base "
                f"source(s): {sources}"
            )

        return (
            "The AI assistant is temporarily unavailable. "
            "Please try again in a moment."
        )
