#!/usr/bin/env bash
set -euo pipefail
umask 077
repo="$HOME/kanban-sandbox"
origin="$HOME/kanban-sandbox-origin.git"
if [[ -e "$repo" || -e "$origin" ]]; then
  echo "Demo paths already exist. Inspect them or set create_demo=false." >&2
  exit 1
fi
git init -q --bare -b main "$origin"
git init -q -b main "$repo"
cd "$repo"
git config user.name "Hermes Demo"
git config user.email "demo@localhost"
printf '# Demo\n\nBuild with cc hello.c -o hello and run ./hello.\n' > README.md
printf '#include <stdio.h>\nint main(void) { puts("Hello"); return 0; }\n' > hello.c
git add README.md hello.c
git commit -qm "Initial demo"
git remote add origin "$origin"
git push -qu origin main
touch "$HERMES_HOME/.demo-ready"
