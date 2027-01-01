# Security Policy

## Supported versions

Only the latest commit on `main` is supported. Older releases and branches
receive no security updates.

## How to report a vulnerability

Please use [GitHub private vulnerability reporting](https://github.com/stadytady/hermes-kanban-agents/security/advisories/new)
instead of a public issue. Include the affected file, the reproduction steps
and the impact. You will get a response within a few days; coordinated fixes
are released as regular commits on `main`.

## In scope

- `plugins/ticket-roles` — role boundaries, `review_check` isolation
  (Landlock, seccomp, rlimits) and the evidence journal.
- `docker/` and `compose.yaml` — container entrypoint, secrets handling,
  mounted volumes.
- `iac/` — the Ansible playbook, systemd unit and the CI microVM scripts.

## Out of scope

- Weaknesses of the pinned upstream Hermes image
  (`nousresearch/hermes-agent@sha256:ddd4943c…`); report those upstream.
- Social engineering of model workers (prompt injection) that does not bypass
  the plugin guards. The model output is treated as untrusted input, and the
  plugin must contain it — bypassing a guard with a crafted tool call is in
  scope, a model merely misbehaving within its granted tools is not.
- Compromise of a configured model provider or the machine running the stack.

## Known design boundaries

The `terminal` guard blocks `git push`/`git merge` to protected branches with
a regular expression. It is a convenience layer, not a security boundary:
merging to `main` must also be enforced by branch protection on the Git
server, which this repository documents but cannot configure itself.
