"""LangGraph wrapper for the same bounded agent cycle; falls back cleanly."""
def build_graph(max_attempts=3):
    try:
        from langgraph.graph import StateGraph, END
        from workflow.state import AgentState
        from agents.investigation_agent import investigate
        from prompt_engine.adaptive_selector import choose_strategy
        from prompt_engine.prompt_templates import build_prompt
        from agents.fix_generation_agent import generate_fix
        from tools.validation_tools import validate
    except ImportError:
        return None
    graph = StateGraph(AgentState)
    def investigation(s): return {"diagnosis": investigate(s["log"], s.get("workflow", ""))}
    def prompt(s):
        strategy, reason = choose_strategy(s["diagnosis"], s.get("attempt", 1), s.get("previous_strategy"), s.get("feedback", ""))
        return {"strategy": strategy, "reason": reason, "prompt": build_prompt(strategy, s["diagnosis"], s["log"], s.get("workflow", ""), s.get("feedback", ""))}
    def fix(s): return {"fix": generate_fix(s["diagnosis"], s["prompt"])}
    def validation(s):
        result = validate(s["diagnosis"], s.get("workflow", ""))
        entry = {"attempt": s.get("attempt", 1), "strategy": s["strategy"],
                 "previous_strategy": s.get("previous_strategy"), "reason": s["reason"],
                 "prompt": s["prompt"], "diagnosis": s["diagnosis"], "fix": s["fix"], "validation": result}
        history = list(s.get("history", [])) + [entry]
        updates = {"validation": result, "history": history}
        if not result["passed"] and s.get("attempt", 1) < max_attempts:
            updates.update({"previous_strategy": s["strategy"], "feedback": result["details"], "attempt": s.get("attempt", 1) + 1})
        return updates
    def route(s):
        return "done" if s["validation"]["passed"] or s.get("attempt", 1) >= max_attempts else "prompt"
    graph.add_node("investigate", investigation); graph.add_node("prompt", prompt)
    graph.add_node("fix", fix); graph.add_node("validate", validation)
    graph.set_entry_point("investigate"); graph.add_edge("investigate", "prompt")
    graph.add_edge("prompt", "fix"); graph.add_edge("fix", "validate")
    graph.add_conditional_edges("validate", route, {"prompt": "prompt", "done": END})
    return graph.compile()


def build_repository_graph(max_attempts=3, approval_pause=False, checkpointer=None):
    """Bounded repository loop with an optional resumable human approval interrupt."""
    try:
        from langgraph.graph import StateGraph, END
        from langgraph.types import interrupt
        from workflow.state import AgentState
        from agents.repository_agent import _investigate_state, _attempt_state
    except ImportError:
        return None
    graph = StateGraph(AgentState)
    graph.add_node("investigate_repository", _investigate_state)
    graph.add_node("remediate_attempt", _attempt_state)
    graph.set_entry_point("investigate_repository")
    graph.add_edge("investigate_repository", "remediate_attempt")
    def route(state):
        latest = state.get("latest", {})
        if state.get("validation", {}).get("passed"):
            patch_applied = latest.get("patch_application", {}).get("applied")
            if not latest.get("changes") or not patch_applied:
                return "done"
            return "approval" if approval_pause else "done"
        if (
            latest.get("blocked")
            or latest.get("retryable") is False
            or state.get("attempt", 1) > max_attempts
        ):
            return "done"
        return "retry"
    graph.add_conditional_edges("remediate_attempt", route, {"retry": "remediate_attempt", "approval": "approval", "done": END})
    if approval_pause:
        from agents.approval_agent import apply_after_approval
        def approval_node(state, config):
            callback = config.get("configurable", {}).get("on_event")
            if callback: callback("Approval requested; workflow is paused")
            decision = interrupt({"investigation_id": state.get("session_id"),
                                  "root_cause": state["diagnosis"]["root_cause"],
                                  "diff": state.get("diff", ""),
                                  "changes": state.get("changes", []),
                                  "files": state.get("latest", {}).get("patch_application", {}).get("files", []),
                                  "validation": state.get("validation", {})})
            if decision == "approve":
                outcome = {"status": "validated", "validation": state["validation"],
                           "changes": state.get("changes", []), "diff": state.get("diff", ""),
                           "repository": state["repository"], "original_state": state["original_state"]}
                application = apply_after_approval(outcome)
                status = "applied" if application.get("applied") else "application_failed"
                message = "Approved fix applied." if status == "applied" else application.get("error", "Approved fix could not be applied.")
                approval_status = "approved"
            else:
                application = {"applied": False, "error": "Developer rejected the proposed changes."}
                status, message, approval_status = "rejected", application["error"], "rejected"
            if callback: callback(message)
            return {"approval_status": approval_status, "remediation_status": status,
                    "application_result": application}
        graph.add_node("approval", approval_node)
        graph.add_edge("approval", END)
    if approval_pause:
        try:
            if checkpointer is None:
                from langgraph.checkpoint.memory import MemorySaver
                checkpointer = MemorySaver()
            return graph.compile(checkpointer=checkpointer)
        except ImportError as exc:
            raise RuntimeError("LangGraph memory checkpoint support is required for API approval pause/resume.") from exc
    return graph.compile()
