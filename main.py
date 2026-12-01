"""CLI entry point for repository-aware CI/CD remediation."""
import argparse
from pathlib import Path
from agents.orchestrator import run_agent
from tools.log_parser import read_log

ROOT = Path(__file__).parent
SAMPLES = {name: ROOT / f"samples/{name}_failure.log" for name in ("dependency", "yaml", "build", "test")}

def _approval(outcome):
    print("\nDo you approve applying these changes to your original repository?")
    print("Root cause:", outcome["diagnosis"]["root_cause"])
    print("Evidence:")
    for item in outcome["diagnosis"].get("confirmed_evidence", outcome["diagnosis"].get("evidence", [])): print(" -", item)
    for item in outcome["diagnosis"].get("repository_evidence", []): print(" -", item)
    print("Modified files:", ", ".join(outcome["attempts"][-1].get("patch_application", {}).get("files", [])))
    print("Fix:", outcome["fix"].get("summary"))
    print("Risks:", "; ".join(outcome["fix"].get("risks", [])) or "None stated")
    print("Assumptions:", "; ".join(outcome["fix"].get("assumptions", [])) or "None stated")
    print("\nComplete validated diff:\n" + outcome["diff"])
    print("\nValidation results:")
    for check in outcome["validation"].get("checks", []):
        print(f" - {check['name']}: {check.get('status', 'passed' if check.get('passed') else 'failed')} — {check['details']}")
    while True:
        choice = input("\n1. Approve and apply\n2. Reject\n3. Review diff again\nChoice: ").strip()
        if choice == "3": print("\n" + outcome["diff"]); continue
        if choice == "2":
            print("Rejected. Original repository left unchanged.")
            return
        if choice == "1":
            from agents.approval_agent import apply_after_approval
            result = apply_after_approval(outcome)
            if result.get("applied"):
                print(f"\nApproved changes applied on branch {result['branch']}.")
                print("Files:", ", ".join(result["files"]))
                print("Rollback guidance:", result["rollback"])
            else:
                print("\nChanges were not applied:", result.get("error", "unknown error"))
            return
        print("Choose 1, 2, or 3.")

def show(outcome):
    print("\nDiagnosis:", outcome["diagnosis"]["category"], "—", outcome["diagnosis"]["root_cause"])
    print("Confidence:", f"{outcome['diagnosis']['confidence']:.0%}")
    if outcome["diagnosis"].get("missing_information"):
        print("Missing information:", "; ".join(outcome["diagnosis"]["missing_information"]))
    if outcome["diagnosis"].get("workflow_step"):
        print("Affected workflow step:", outcome["diagnosis"]["workflow_step"])
    for item in outcome["attempts"]:
        print(f"\nAttempt {item['attempt']}: {item['strategy']} — {item['reason']}")
        print("Proposed fix:", item["fix"].get("summary"))
        print("Explanation:", item["fix"].get("explanation"))
        if item["fix"].get("note"): print("Fix generation:", item["fix"]["note"])
        print("Patch application:", item["patch_application"].get("error") or (", ".join(item["patch_application"].get("files", [])) if item["patch_application"].get("applied") else "no patch applied"))
        print("Validation:", item["validation"]["status"], "—", item["validation"]["details"])
        if outcome["status"] != "validated" and item.get("diff"):
            print("Candidate diff (not applied):\n" + item["diff"])
    print("\nDetailed report:", outcome["report_dir"])
    if outcome["status"] == "validated":
        _approval(outcome)
    else:
        print("No fully verified fix is available. The original repository was not modified.")
        if outcome["fix"].get("model") == "offline-rules" and not outcome.get("changes"):
            print("No approval was requested because no patch was generated. Configure GEMINI_API_KEY in the project's .env file to enable Gemini patch generation.")
        print("Review validation checks and the saved diff/report before retrying.")

def main():
    parser = argparse.ArgumentParser(description="Repository-aware GitHub Actions troubleshooting and remediation")
    parser.add_argument("--repo", help="local repository directory")
    parser.add_argument("--log", help="GitHub Actions failure log file")
    parser.add_argument("--workflow", help="workflow YAML path relative to repository")
    parser.add_argument("--demo", choices=["dependency", "yaml", "build", "test"], help="run a legacy parser-only sample")
    parser.add_argument("--evaluate", action="store_true", help="run the sample prompt evaluation")
    args = parser.parse_args()
    if args.evaluate:
        from evaluation.evaluator import run_evaluation
        print(run_evaluation(ROOT / "evaluation/dataset.json")); return
    if args.demo:
        workflow = (ROOT / "samples/sample_workflow.yml").read_text(encoding="utf-8") if args.demo != "yaml" else ""
        outcome = run_agent(read_log(SAMPLES[args.demo]), workflow, on_event=lambda x: print("[agent]", x))
        print("\nLegacy sample diagnosis:", outcome["diagnosis"]["root_cause"])
        print("Suggested correction:", outcome["fix"].get("summary"))
        print("Validation:", outcome["validation"]["details"])
        print("This parser-only sample cannot validate or apply a repository patch.")
        return
    repo = args.repo or input("Repository directory path: ").strip().strip('"')
    log_path = args.log or input("GitHub Actions failure log path: ").strip().strip('"')
    if not Path(repo).is_dir(): raise SystemExit("Repository directory not found.")
    if not Path(log_path).is_file(): raise SystemExit("Log file not found.")
    workflow = args.workflow
    if workflow is None:
        workflow = input("Workflow YAML path relative to repository (optional; auto-detected if there is one): ").strip().strip('"') or None
    print("[1] Investigating pipeline logs and repository files…")
    from agents.repository_agent import run_repository_agent
    try:
        outcome = run_repository_agent(repo, read_log(log_path), workflow, on_event=lambda x: print("[agent]", x))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Could not complete repository investigation: {exc}") from exc
    show(outcome)

if __name__ == "__main__": main()
