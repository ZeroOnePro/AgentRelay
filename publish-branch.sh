#!/usr/bin/env bash
set -euo pipefail
# Local operator only: publish a reviewed exact branch commit; never force-push.
[[ $# == 3 ]] || { echo 'Usage: bash publish-branch.sh PROJECT harness/NAME EXPECTED_COMMIT'; exit 1; }
PROJECT=$1; BRANCH=$2; EXPECTED=$3
[[ "$PROJECT" =~ ^[A-Za-z0-9._-]+$ && "$PROJECT" != "." && "$PROJECT" != ".." ]]
[[ "$BRANCH" =~ ^harness/[A-Za-z0-9][A-Za-z0-9_-]{0,79}$ ]]
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ || "$EXPECTED" =~ ^[a-f0-9]{64}$ ]]
WORK=$(python3 - "$HOME/.config/wsl-dev-harness/config.json" "$PROJECT" <<'PY'
import json,sys
from pathlib import Path
c=json.loads(Path(sys.argv[1]).read_text())
name=sys.argv[2]
assert name in c['projects'], 'project not allowlisted'
root=Path(c['workspace']).expanduser().resolve()
p=root/name
assert p.is_dir() and not p.is_symlink() and p.resolve().parent==root
print(p)
PY
)
ACTUAL=$(git -C "$WORK" rev-parse --verify "refs/heads/$BRANCH")
[[ "$ACTUAL" == "$EXPECTED" ]] || { echo 'Branch commit changed; review again.'; exit 1; }
URL=$(git -C "$WORK" remote get-url --push origin)
# Do not print URLs containing embedded credentials or arbitrary transport helpers.
if [[ ! "$URL" =~ ^git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && ! "$URL" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo 'Origin is not a plain GitHub SSH/HTTPS URL. Review and push manually.' >&2; exit 1
fi
git -C "$WORK" show --stat --oneline "$EXPECTED"
printf 'Push %s to %s as %s? Type PUSH: ' "$EXPECTED" "$URL" "$BRANCH" >/dev/tty
read -r CONFIRM </dev/tty
[[ "$CONFIRM" == PUSH ]] || { echo 'Cancelled'; exit 1; }
[[ "$(git -C "$WORK" rev-parse --verify "refs/heads/$BRANCH")" == "$EXPECTED" ]]
git -C "$WORK" push origin "$EXPECTED:refs/heads/$BRANCH"
