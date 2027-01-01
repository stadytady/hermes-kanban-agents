# Independent review

Read [the ticket](ticket.md), derive your own cases and compare them with [the submission](implementation.md). These are examples, not evidence. Use the latest submitted SHA and actual results.

Report in `tests` only checks you ran yourself through `review_check`: `command` is the exact string passed to the tool, `exit_code` is the code it returned, and `result` is what you observed. The plugin records every `review_check` run for the card and rejects a report that cites a command or exit code which was not executed against the submitted commit.

## Approval

Use `kanban_complete(summary=..., metadata=report)`. Include the SHA, key checks and any limits in the summary. LOW requires focused evidence. MEDIUM also requires independent and regression evidence. HIGH additionally requires nonempty `security` and `rollback` fields describing what you verified.

```json
{
  "verdict": "APPROVE",
  "branch": "task/status-export",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "risk": "MEDIUM",
  "criteria": {"AC-01": "PASS", "AC-02": "PASS"},
  "tests": [
    {"command": "pytest -q tests/test_cli.py", "exit_code": 0, "result": "AC-02, 4 passed"},
    {"command": "echo ready > \"$TMPDIR/expected\" && cmp \"$TMPDIR/expected\" actual.txt", "exit_code": 0, "result": "AC-01, exact match"}
  ],
  "independent": "Replaced a longer pre-existing file and checked that no trailing bytes remained.",
  "regression": "Existing CLI consumers still read a single record.",
  "findings": []
}
```

## Changes or escalation

For the first two unsuccessful reviews, pass the entire JSON object serialized as a string to `kanban_request_changes(reason=...)`. On the third unsuccessful review change the verdict to `ESCALATE` and send the serialized report to `kanban_block(reason=...)`. State the unresolved issue and what the human needs to decide. A genuine external blocker can always be reported as a plain-text reason.

```json
{
  "verdict": "REQUEST_CHANGES",
  "branch": "task/status-export",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "risk": "MEDIUM",
  "criteria": {"AC-01": "FAIL", "AC-02": "PASS"},
  "tests": [
    {"command": "echo ready > \"$TMPDIR/expected\" && cmp \"$TMPDIR/expected\" actual.txt", "exit_code": 1, "result": "AC-01, actual file has trailing bytes"},
    {"command": "pytest -q tests/test_cli.py", "exit_code": 0, "result": "AC-02, 4 passed"}
  ],
  "independent": "Exported into an existing longer file.",
  "regression": "Batch import reads a spurious second status.",
  "findings": [{
    "severity": "MAJOR",
    "location": "export.py:42",
    "impact": "Expected one status line. The previous second line survives.",
    "fix": "Truncate the output before writing and add a regression test.",
    "verify": "Start with a two-line file, export once and compare all bytes."
  }]
}
```

Use UNVERIFIED for missing evidence on a negative verdict. CRITICAL and MAJOR block acceptance. A MINOR finding requires a boolean `blocking`. SUGGESTION and NITPICK are advisory.
