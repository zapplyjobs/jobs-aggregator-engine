#!/usr/bin/env bash
# unlock-lint - INF-TRANSCRYPT-CRYPTPATH-GUARD-1
# Fails if any workflow checks out the repo and invokes node without a transcrypt unlock step.
set -u
fail=0
for f in .github/workflows/*.yml .github/workflows/*.yaml; do
  [ -f "$f" ] || continue
  has_checkout=$(grep -q 'actions/checkout' "$f" && echo 1 || echo 0)
  runs_node=$(grep -Eq '(^|[[:space:]])(node|npx)([[:space:]]|$)|node +[^|]*\.js' "$f" && echo 1 || echo 0)
  has_tc=$(grep -qi transcrypt "$f" && echo 1 || echo 0)
  if [ "$has_checkout" = "1" ] && [ "$runs_node" = "1" ] && [ "$has_tc" = "0" ]; then
    echo "FAIL: $f checks out repo and invokes node with NO transcrypt unlock"
    fail=1
  fi
done
[ "$fail" = "0" ] && echo "unlock-lint: all workflows OK"
exit $fail
