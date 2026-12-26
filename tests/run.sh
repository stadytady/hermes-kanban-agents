#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
for role in orchestrator implementer reviewer; do
  export HERMES_HOME="${PROFILES_ROOT:-$HOME/.hermes/profiles}/$role"
  test -f "$HERMES_HOME/plugins/ticket-roles/plugin.yaml"
  HERMES_KANBAN_TASK=probe hermes --run-module timeit -n1 -r1 'exec(open("schema.py").read())'
  hermes --run-module timeit -n1 -r1 'exec(open("verify.py").read())'
done
