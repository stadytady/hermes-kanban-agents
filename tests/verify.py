import os, tempfile, sqlite3, json
from pathlib import Path
from hermes_cli.plugins import discover_plugins,get_pre_tool_call_block_message as block
from tools.registry import registry
from hermes_cli.kanban_db_dispatch import _resolve_worker_cli_toolsets
home=os.environ['HERMES_HOME']
role=Path(home).name
discover_plugins()
print(role,_resolve_worker_cli_toolsets(home))
with tempfile.TemporaryDirectory() as t:
 db=t+'/test.db'
 os.environ.update(HERMES_KANBAN_TASK='probe',HERMES_KANBAN_DB=db,HERMES_KANBAN_WORKSPACE=t+'/checkout')
 c=sqlite3.connect(db)
 c.executescript('create table tasks (id,assignee,status,body);create table task_events(task_id,kind);')
 c.execute('insert into tasks values(?,?,?,?)',('probe',role,'running','code'));c.commit()
 assert bool(block('kanban_complete',{}))==(role!='orchestrator')
 c.execute('update tasks set body=?',('Analysis only. No file changes, commits, push or review.',));c.commit()
 assert bool(block('kanban_complete',{}))==(role=='reviewer')
 c.execute("insert into task_events values('probe','review_requested')");c.commit()
 assert bool(block('kanban_complete',{}))==(role!='reviewer')
 c.execute("update tasks set assignee='foreign'");c.commit()
 assert block('kanban_complete',{})
 assert block('terminal',{'command':'git push origin main'})
 assert block('terminal',{'command':'git merge feature'})
 assert bool(block('terminal',{'command':'git push -u origin task/topic'}))==(role!='implementer')
 assert bool(block('kanban_create',{'assignee':'implementer'}))==(role!='orchestrator')
 assert bool(block('kanban_request_changes',{}))==(role!='reviewer')
 assert bool(block('kanban_request_review',{'reviewer':'reviewer'}))==(role!='implementer')
 print('role tests OK')
 if role=='reviewer':
  check=registry.get_entry('review_check').handler
  import subprocess
  repo = Path(t)/'checkout'
  subprocess.run(['git','init','-q',str(repo)],check=True)
  (repo/'probe.c').write_text('int main(void){return 0;}')
  (Path(t)/'outside').write_text('fixture')
  for cmd in ['git status --short && cc probe.c -o "$TMPDIR/probe" && "$TMPDIR/probe"',
              'test -r probe.c && ! ( : >> probe.c ) && ! ( : >> .git/HEAD ) && ! cat ../outside']:
   res=json.loads(check({'command':cmd}))
   print(res)
   assert res.get('exit_code')==0
  res=json.loads(check({'command':"python3 -I -S -c 'import socket; socket.socket()'"}))
  assert res.get('exit_code') and 'PermissionError' in res['output'], res
 c.close()
