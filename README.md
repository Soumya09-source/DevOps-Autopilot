# Self-Adaptive Prompt Engineering for CI/CD Troubleshooting

A Python CLI agent that investigates a local repository and GitHub Actions failure logs, proposes exact file replacements, applies them only to a disposable copy, validates there, and waits for explicit approval before applying a validated patch on a new Git branch.

## Install

Requires Python 3.10+, Docker Desktop or Docker Engine for repository build/test validation, and Git for approved application to the original repository.

```powershell
cd C:\path\to\devops-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Optional Gemini setup: copy `.env.example` to `.env` and set `GEMINI_API_KEY` (and optionally `GEMINI_MODEL`). `python-dotenv` loads that file. Without a key, diagnosis and safety checks still run, but the offline fix generator intentionally emits no actionable patch; it will not fabricate a correction.

## Run

Interactive repository-aware run:

```powershell
python main.py
```

The CLI asks for a repository directory, failure log file, and optional workflow YAML path relative to the repository. If the repository has exactly one GitHub Actions workflow, it is parsed automatically; specify the path when there are several. Arguments are also supported:

```powershell
python main.py --repo .\my-project --log .\failure.log --workflow .github\workflows\ci.yml
```

Run legacy parser examples with `python main.py --demo dependency` (these samples do not exercise repository patching). Run the prompt evaluation with `python main.py --evaluate`.

## Architecture

- `agents/investigation_agent.py` combines redacted log evidence, workflow syntax, project type, and bounded repository context.
- `tools/repository_inspector.py` identifies dependency manifests, workflows, relevant source/configuration files, and project type.
- `prompt_engine/` selects distinct prompting strategies and includes repository and prior validation context.
- `agents/fix_generation_agent.py` requests a structured array of exact file replacements from Gemini. It has no repository write access.
- `tools/workspace_manager.py` makes a fresh temporary repository copy per attempt, excluding VCS data, caches, virtual environments, package modules, binaries, symlinks, and sensitive files.
- `tools/patch_applier.py` rejects traversal, sensitive paths, stale or ambiguous source text, and overwrites. It applies changes transactionally only inside that temporary copy.
- `tools/validation_tools.py` checks YAML, JSON, TOML, INI, and XML syntax and uses only predefined Python/npm validation commands. Commands run in a local Docker image with network disabled, non-root UID, memory/CPU/process limits, and a read-only container root. The disposable repository is mounted read-only; Python uses `PYTHONPATH=/workspace`, disables pytest's cache provider, and installs offline dependencies to a separate disposable mount when needed. It never executes LLM-generated shell commands. The image platform must match the Docker daemon (including ARM64); missing or mismatched images are pulled only when `DEVOPS_AGENT_AUTO_PULL_IMAGES=true`.
- `workflow/graph.py` keeps investigation and bounded feedback retries in LangGraph when installed. Retries use a fresh copy of the original repository and stop at three attempts. The API workflow interrupts for explicit developer approval only after validation succeeds; CLI approval is also explicit.
- `agents/approval_agent.py` and `tools/git_manager.py` require a validated patch and explicit approval, recheck repository content/HEAD/branch and Git cleanliness, create a new branch, apply the same structured changes, and compare the resulting diff with the reviewed diff. No commit, push, or PR is created.

## Validation and status meaning

The report lists Docker availability, image availability, dependency installation, syntax, build, tests, and failure-specific verification separately, including stdout, stderr, exit code, and unavailable states. A validation cannot pass when Docker, an applicable check, or required dependency installation is unavailable or fails. Dependency checks use offline-only package installation; npm lifecycle scripts are disabled during install. Python tests run only when tests/configuration are present; Node tests/build use existing `package.json` scripts. Docker images can be selected with `DEVOPS_AGENT_PYTHON_IMAGE` and `DEVOPS_AGENT_NODE_IMAGE`; missing images are pulled only if `DEVOPS_AGENT_AUTO_PULL_IMAGES=true` is explicitly configured. Python requirements and npm lockfile installs are supported; unsupported package managers remain unverified.

Build the dedicated Python validation image once before validating Python repositories:

```sh
docker build \
  --tag devops-agent-python-validation:3.12-pytest-8.3.5 \
  --file docker/python-validation/Dockerfile \
  docker/python-validation
```

The build context contains only the Dockerfile. The image is based on `python:3.12-slim` and installs pinned `pytest==8.3.5`; it does not copy application files, `.env`, or secrets. Python validation uses this local image by default. You can override it with `DEVOPS_AGENT_PYTHON_IMAGE`; Node validation continues to use `DEVOPS_AGENT_NODE_IMAGE`.

Only a relevant check can confirm the reported failure category: workflow YAML corrections require a changed YAML file that parses; dependency errors require offline dependency installation; build errors require the allowlisted build/syntax command; test failures require the repository test suite to pass. A green configuration parse by itself is never presented as a successful fix. If required checks cannot run or the failure category is unknown, the result remains unresolved and the approval/apply path is disabled.

When the diagnosis is `unknown` or `ambiguous`, the agent stops before prompt/fix generation and validation. Provide one CI run's complete output for the failing job/step, its workflow YAML, and relevant dependency/runtime versions; combining unrelated service logs can hide the first failure and is not enough evidence for a safe patch.

This validation is deliberately bounded. It does not replay arbitrary workflow commands, provision services, or access the network. Projects requiring those steps remain unverified and need a separate safe validation policy or CI run.

## Safety and limitations

- The original repository is read-only until the developer selects **Approve and apply**.
- Approval application requires a clean original worktree. Existing or newly introduced uncommitted changes block branch creation so unrelated developer edits are never carried to the remediation branch; patch-target changes are separately rejected.
- Repositories without Git can be inspected and validated, but the approval tool will not apply the patch.
- Docker must be installed and running. Automatic image pulls are disabled by default; set `DEVOPS_AGENT_AUTO_PULL_IMAGES=true` to enable them. This tool will not silently fall back to executing repository scripts on the host.
- Repository context is capped and excludes common secret files. Common secret-like values are redacted before prompting, reporting, and output. Treat logs and source files as untrusted input.
- A successful check covers only the applicable checks that actually ran. It does not guarantee production behavior, external service behavior, or a full GitHub Actions replay.
- Temporary workspaces are removed after each attempt. Diffs and redacted validation reports are preserved in `storage/remediations/<run-id>/`; execution summaries are appended to `storage/history.json`.

## Tests

From this directory, run `pytest -q`. Tests use temporary directories and mocks; they do not modify a real repository or invoke Docker.

Frontend component tests run with `cd frontend && npm test`; verify the production bundle with `cd frontend && npm run build`.

## Local web interface

The web application is an additive control panel. The existing CLI remains available as `python main.py`; the API calls the same `run_repository_agent` entry point and uses the existing LangGraph repository workflow, patch generator, isolated validation, and approval agent.

### Configure and start the backend

Install the Python dependencies (including the API and SQLite checkpoint packages) from this directory. Copy `.env.example` to `.env` if you need to configure Gemini or local API settings. Keep Gemini credentials in the backend `.env`; never put them in the frontend environment file.

Set `DEVOPS_ALLOWED_REPO_ROOTS` to one or more trusted repository parent directories, separated by `;` on Windows or `:` on Unix. The default is the current user's `Documents/Codex` directory. Repository paths submitted by the browser must resolve below one of these roots. The API accepts public GitHub HTTPS repository-root URLs and shallow-clones them into `storage/github_repositories/`. It does not clone arbitrary hosts or expose directory browsing. Private repositories are not supported; no GitHub credential is sent from the browser.

Start the server from the project root:

```powershell
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

The API docs are at `http://localhost:8000/docs` and health is at `http://localhost:8000/api/health`. Investigation state and resumable approval checkpoints are stored below `storage/`; those runtime files are ignored by Git.

### Start the frontend

In a second terminal:

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

Open `http://localhost:5173`. `VITE_API_BASE_URL` and `VITE_WS_BASE_URL` configure the API and WebSocket endpoints. The backend allows only the configured local frontend origins (`DEVOPS_FRONTEND_ORIGINS`). The browser uploads logs and can either send a local repository path (validated under the configured roots) or a public GitHub HTTPS repository URL. For GitHub URLs, the API server must have Git and outbound HTTPS access; it shallow-clones the default branch into a managed folder. Private GitHub repositories are not supported.

### API and workflow behavior

- `POST /api/investigations` starts a background investigation from exactly one local repository path or public GitHub HTTPS URL, and either an uploaded log or one of the built-in sample logs. Workflow uploads must match a workflow already in that repository.
- `GET /api/dashboard`, `/api/history`, and `/api/investigations/{id}` expose recorded backend results. Diff and validation routes return the generated candidate and actual validation report.
- `WS /ws/investigations/{id}` streams ordered backend events; the UI reconnects and resumes from its last event sequence.
- The API enables the LangGraph approval interrupt and SQLite checkpointing. At a validated fix, the browser can approve or reject; approval resumes the existing Python workflow and uses the existing Git safety checks. The frontend never writes patches to a repository. For a GitHub URL, approval creates a branch and applies changes only in the managed local clone; it never pushes to GitHub. A stopped API can resume a submitted decision from its saved checkpoint.
- Sample mode uses the existing files in `samples/` and runs the real repository workflow against the repository supplied in the form. It is labeled as a sample in the UI.

### Troubleshooting

- **Backend disconnected:** confirm the API is running on port 8000 and `/api/health` responds. Check `VITE_API_BASE_URL`, `VITE_WS_BASE_URL`, and `DEVOPS_FRONTEND_ORIGINS` if you changed ports.
- **Repository path rejected:** include its parent in `DEVOPS_ALLOWED_REPO_ROOTS`, restart the API, and submit the full local path.
- **GitHub clone fails:** use a public repository root URL in the form `https://github.com/owner/repository`, install Git on the API machine, and verify outbound HTTPS access. Private repos and subdirectory URLs are not supported.
- **Approval cannot continue after restart:** ensure `langgraph-checkpoint-sqlite` is installed and keep the `storage/checkpoints.sqlite` files between restarts.
- **No patch or validation unavailable:** the agent needs an available patch generator and supported validation environment. A syntax check alone does not establish that a CI failure was fixed; Docker/image or offline dependency limitations can leave a run unresolved.
- **Frontend package install issues:** use a current Node.js/npm installation. Frontend secrets are not supported or needed; configure API credentials only on the Python backend.
