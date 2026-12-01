import asyncio
import json
from api import session_manager


def test_repository_path_must_stay_under_configured_root(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    repository = allowed / "repo"
    repository.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("DEVOPS_ALLOWED_REPO_ROOTS", str(allowed))

    assert session_manager.validate_repository_path(str(repository)) == repository.resolve()
    try:
        session_manager.validate_repository_path(str(outside))
    except ValueError as exc:
        assert "outside" in str(exc)
    else:
        raise AssertionError("Paths outside configured roots must be rejected")


def test_event_type_maps_agent_progress_to_ui_stages():
    assert session_manager._event_type("Prompt strategy selected: few-shot") == "prompt_strategy"
    assert session_manager._event_type("Feedback refinement attempt 2 started") == "feedback_refinement"
    assert session_manager._event_type("Repository inspection completed: 9 relevant files found") == "repository_inspection"
    assert session_manager._event_type("Failure analysis completed: unknown") == "failure_analysis"
    assert session_manager._event_type("Patch application failed: no changes") == "patch_application"
    assert session_manager._event_type("Approved fix applied.") == "repository_update"


def test_public_outcome_keeps_full_prompt_and_available_repository_excerpt():
    prompt = "context " * 1000
    excerpt = "source " * 1000
    outcome = session_manager._public_outcome({
        "attempts": [{"attempt": 1, "prompt": prompt}],
        "repo_context": {"context": f"\n--- source.py ---\n{excerpt}"},
    })
    assert outcome["attempts"][0]["prompt"] == prompt
    assert outcome["repository_analysis"]["source_excerpts"][0]["content"] == excerpt


def test_original_log_is_redacted_and_survives_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(session_manager, "STORE_DIR", tmp_path)
    manager = session_manager.SessionManager()
    session = session_manager.Session(id="a" * 32, repository=str(tmp_path), original_log="GEMINI_API_KEY=supersecret")
    manager._persist(session)

    reloaded = session_manager.SessionManager().get("a" * 32)
    assert reloaded.original_log == "GEMINI_API_KEY=[REDACTED]"


def test_saved_approval_decision_resumes_after_manager_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(session_manager, "STORE_DIR", tmp_path)
    (tmp_path / "investigation.json").write_text(json.dumps({
        "id": "investigation", "repository": str(tmp_path), "status": "resuming",
        "decision": "approve", "decision_request_id": "approval-request-123",
        "approval_preview": {"diff": "actual diff"}, "events": []
    }), encoding="utf-8")
    manager = session_manager.SessionManager()
    resumed = []

    async def resume(session, decision):
        resumed.append((session.id, decision))

    manager._resume_checkpoint = resume

    async def recover():
        await manager.recover_pending_resumes()
        await manager.sessions["investigation"].task

    asyncio.run(recover())
    assert resumed == [("investigation", "approve")]
