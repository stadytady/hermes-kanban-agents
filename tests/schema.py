from model_tools import get_tool_definitions
import os
from hermes_cli.kanban_db_dispatch import _resolve_worker_cli_toolsets as resolve
from hermes_cli.plugins import get_pre_tool_call_block_message as block
home=os.environ["HERMES_HOME"]
names=[t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=resolve(home),quiet_mode=True)]
print(home,[n for n in names if not block(n,dict(assignee="implementer",reviewer="reviewer"))])
assert ('review_check' in names)==home.endswith('reviewer')
assert ('terminal' in names)==home.endswith('implementer')
assert 'tool_call' not in names
