# Hermes Kanban setup and maintenance

This guide is for the external agent working in this repository. Each Hermes worker follows its own `profiles/<role>/SOUL.md`. The [ticket-roles plugin](plugins/ticket-roles/README.md) checks tool calls at runtime.

## 1. Determine the scope

- **Repository, GitHub or CI only.** Stay within the checkout and GitHub. Do not connect to servers, switch Docker contexts, change live services or modify operational boards. Check the workflow for the requested commit. Prefer an authorized manual run over pushing an empty commit.
- **Install or update.** Use the root `compose.yaml` and the official Nous Research image pinned by digest. No image build is required. Work only on the host or Docker context the user identified.
- **Native installation.** Use this path only when the user requests it. Follow [the Ansible guide](iac/README.md) for a new Linux host or [the manual guide](NATIVE.md) for an existing installation. Never point two Gateways at the same board database.

Keep documentation, coding and diagnostic tasks within their requested scope. Never use an example address as a real deployment target.

## 2. Inspect the target before making changes

Read `README.md`, `compose.yaml`, `docker/start.py` and `docker/README.md`. For an authorized deployment, run these checks from the repository root.

```bash
git status --short
docker context show
docker version
docker compose version
docker compose ls
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}'
```

Check the effective Docker endpoint, including `DOCKER_HOST`, `DOCKER_CONTEXT`, Compose project name and local override files. If the endpoint differs from the intended host, resolve the discrepancy before connecting. Bind-mount sources must exist on the Docker host. Prefer Linux x86-64 with Compose v2. Install missing system packages only when authorized.

For an existing deployment, identify the checkout, project, data volume and active tasks. Keep the project name stable to avoid creating an empty board. Prepare a protected backup of state and configuration before migration or changes. Do not interrupt active tickets. Never use `down -v`, `volume prune`, Git resets or directory deletion as troubleshooting shortcuts.

## 3. Collect the missing inputs

Reuse existing settings without revealing credentials. Ask one concise question covering only the missing items.

- The intended host or Docker context if ambiguous.
- The URL of an OpenAI-compatible API with tool calling.
- One model ID for all roles, or individual IDs for planning, implementation and review.
- The absolute path to the API key file on the target host.
- For coding tasks only, a dedicated checkout, base branch and authorized publishing method.

Never ask for the key in chat. If needed, ask the owner to provision the file outside the repository through their secret manager. If no provider or key is available, run the authorized mock checks and state that live inference remains unconfigured.

Create `.env` from `.env.example` only if missing. Preserve unrelated settings. If using one model, assign it to `MODEL_ORCHESTRATOR`, `MODEL_IMPLEMENTER` and `MODEL_REVIEWER`. Set `MODEL_KEY_FILE` to the file path. Keep credentials out of URLs, Git, logs, build arguments and visible output. Avoid shell tracing and unfiltered dumps of `docker inspect`, `docker compose config`, profile YAML or `.env`.

## 4. Start the container

Run from the repository root after setting the required variables.

```bash
docker compose config --quiet
docker compose pull
docker compose run --rm --no-deps --entrypoint /bin/sh hermes -ec 'test -r /run/secrets/model_key && test -s /run/secrets/model_key'
docker compose up -d --wait --wait-timeout 240
docker compose ps
docker compose exec -T hermes hermes profile list
docker compose exec -T hermes hermes kanban list
```

For permission errors, grant only the access needed by the container UID, accounting for user namespace mappings. Do not make the key world-readable or switch to root. A change to bind-mounted file contents alone may require rerunning `docker/start.py`. During an authorized maintenance window with no active tickets, use `docker compose up -d --force-recreate --wait --wait-timeout 240`. Leave an unchanged healthy instance running.

Keep Gateway ports private. Do not mount the Docker socket or the operator's home directory. Preserve the role names, plugin directory layout and tool restrictions. Never broaden permissions to make a test pass.

## 5. Verify the deployment

The `hermes` service should stay healthy. Expect `orchestrator`, `implementer` and `reviewer` in the profile list and a successful board listing. An empty new board is valid.

Check the role files, plugin and permissions without printing credentials.

```bash
docker compose exec -T hermes sh -ec '
  for role in orchestrator implementer reviewer; do
    p=/opt/data/profiles/$role
    test -s "$p/SOUL.md"
    test -s "$p/plugins/ticket-roles/plugin.yaml"
    test "$(stat -c %a "$p/config.yaml")" = 600
  done
  command -v setpriv
  command -v git
'
```

File presence alone does not establish that the hooks work. Use the role checks and end-to-end mock in CI to verify behavior.

- For authorized Git work, follow the [checkout example](docker/README.md). Verify the intended repository, branch and access. Do not change origin or make a trial push to a live repository.
- Create a live ticket only within the requested scope, accounting for paid API usage. The README example exercises two roles. CI exercises all three without live inference. Never point `tests/mock_kanban.py` at operational data or set `HERMES_FIXTURE=1` on a live service.
- On failure, inspect a limited log excerpt and redact sensitive details. Separate provider errors, tool denials and Git access failures. Report any checks you could not run.

## 6. Maintain the repository

Preserve the exact role names and the standalone line for reports that skip review.

```text
Analysis only. No file changes, commits, push or review.
```

Keep `SOUL.md`, profile YAML, plugin code, documentation and tests in sync when routing changes. When updating the image, synchronize the digest in `compose.yaml`, `.github/workflows/ci.yml`, `iac/ci/microvm.sh` and `iac/molecule/default/converge.yml`. Update the documented version.

Each push triggers [Hermes microVM](https://github.com/stadytady/hermes-kanban-agents/actions/workflows/ci.yml). Check the exact commit SHA. Expect successful syntax and converge steps, idempotence with `changed=0`, verify with `PASS: mock Kanban delivery`, and a successful job conclusion. CI runs Docker directly inside a temporary Ubuntu guest. It does not validate live provider credentials or all settings of a specific Compose host.

### QA contract for ticket-roles 1.3.0

- Keep three profiles. The orchestrator owns observable acceptance criteria and risk, the implementer owns durable automated tests, and the reviewer owns independent QA and the acceptance decision.
- For code work use the [ticket](templates/ticket.md), [implementation](templates/implementation.md) and [review](templates/review.md) examples. Preserve the exact risk and AC syntax. Do not copy example SHAs or invented test results. Existing code tickets without the required fields need their specification updated before handoff.
- Require extra edge and regression evidence at MEDIUM risk. At HIGH risk add security and recovery evidence. Keep independent tests under the reviewer's temporary directory. Never enable the general terminal for that role.
- A third unsuccessful review requires human escalation on the same card. The guard refuses a third return. The reviewer must explicitly call `kanban_block` with the ESCALATE report. A denied tool call leaves the board unchanged.
- Verify all three CI scenarios (`approve`, `rework`, `escalate`). A blocked child in the escalation fixture is the expected outcome. Keep checking that the published commit and the checked-out commit agree. A structured report alone does not establish that the agent ran all relevant checks.
- Reviewer `tests[]` entries must match the evidence journal written by actual `review_check` executions: exact command, actual exit code and the submitted commit. Never edit or disable the journal to make a report pass. The journal is stored next to `HERMES_KANBAN_DB` as `ticket-roles-evidence.jsonl`.
- `review_check` limits default to 120 seconds and 32 000 output bytes. Deployments may raise them with `REVIEW_CHECK_TIMEOUT_SECONDS` (5–300) and `REVIEW_CHECK_MAX_OUTPUT_BYTES` (1024–262144). Do not loosen Landlock or seccomp for slow projects.

## 7. Report the outcome

Use the user's language. State the scope, target, version or digest, health of the Gateway and profiles, attached checkout if applicable, checks performed and remaining limitations. Include the relevant CI link or next verification command. Omit credentials, private data and command history.
