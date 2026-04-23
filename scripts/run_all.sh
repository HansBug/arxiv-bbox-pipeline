#!/bin/bash
# Run the bbox pipeline on every paper in papers/, keep going past failures.
set -u
ROOT="/home/hansbug/arxiv_bbox_pipeline"
mkdir -p "$ROOT/logs"
for p in "$ROOT"/papers/*/; do
  name=$(basename "$p")
  log="$ROOT/logs/$name.log"
  # Skip if already processed (has non-empty vis dir)
  if [ "${1:-}" != "--force" ] && [ -d "$ROOT/out/$name/vis" ] && [ -n "$(ls -A "$ROOT/out/$name/vis" 2>/dev/null)" ]; then
    echo "SKIP $name"
    continue
  fi
  echo "=== RUN $name ==="
  timeout 180 python3 "$ROOT/scripts/pipeline.py" "$p" > "$log" 2>&1 \
    && tail -7 "$log" \
    || { echo "  FAILED (see $log)"; tail -3 "$log" | sed 's/^/  | /'; }
done
