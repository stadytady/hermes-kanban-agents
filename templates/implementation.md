# Implementation handoff

Call `kanban_request_review` with `reviewer="reviewer"`, a concise summary and an object in `metadata`. Copy the exact risk and AC IDs from [the ticket](ticket.md), raising risk if necessary. Replace these illustrative values with actual results and the full published SHA. Use the latest commit on every retry.

Example summary: The exporter now writes one line. The new byte-level test failed on the previous commit. The tests below cover AC-01 and AC-02. No changes were made to other CLI output.

```json
{
  "base": "main",
  "branch": "task/status-export",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "risk": "MEDIUM",
  "criteria": {"AC-01": "PASS", "AC-02": "PASS"},
  "tests": [
    {"command": "pytest -q tests/test_export.py", "exit_code": 0, "result": "AC-01 and AC-02, 6 passed"},
    {"command": "pytest -q tests/test_cli.py", "exit_code": 0, "result": "AC-02, 4 passed"},
    {"command": "cmp expected.txt actual.txt", "exit_code": 0, "result": "AC-01, files identical"}
  ]
}
```

Describe limitations and earlier failed attempts in the summary. Only submit passing final evidence. Resolve failures or report the specific external blocker. Never report skipped checks as passed.
