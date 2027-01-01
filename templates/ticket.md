# Engineering ticket

Use the body below for a code task. Replace the example with real paths and outcomes. Keep Risk and AC lines flush left. Use the same IDs in both reports.

```text
Goal: Export a single status line for the downstream parser.
Repository: /workspace/project
Base: main
Scope: Change the status export and its regression tests only.
Known files: export.py, tests/test_export.py
Risk: MEDIUM
Regression risks: Older clients parse the first line. Extra lines corrupt batch imports.

AC-01: A successful export contains the bytes ready followed by exactly one LF.
AC-02: When the input is missing, the exporter returns 2 and leaves no output file.

Required checks: Run the exporter unit tests, the CLI integration suite and a byte comparison.
Constraints: Preserve other command output. Do not commit generated files.
Handoff: Publish a dedicated branch and confirm the remote SHA. Request review on this card with the risk, all AC results and command evidence. Never merge.
```

Choose LOW for small non-behavioral changes, MEDIUM for typical behavior changes, HIGH for sensitive data, permission changes, payments, migrations or difficult recovery. Add security checks and rollback verification for HIGH. Do not use the report-only marker on a code ticket.

List `Known files:` only when the request or the planner's own context already names them. The orchestrator cannot inspect the repository. When the location is not yet known, write `Localization: implementer` instead of guessing file names.
