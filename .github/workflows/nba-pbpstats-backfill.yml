name: NBA LOCKBOX ULTRA Historical Backfill

on:
  workflow_dispatch:
    inputs:
      batch:
        description: Maximum new game dates to collect
        type: choice
        options: ['1', '3', '5', '7']
        default: '7'

permissions:
  contents: write

concurrency:
  group: lockbox-ultra-backfill
  cancel-in-progress: false

jobs:
  backfill:
    runs-on: ubuntu-latest
    timeout-minutes: 20

    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Collect validated historical data
        id: collect
        env:
          BATCH: ${{ inputs.batch }}
        run: |
          python -m py_compile nba_pbpstats_backfill.py

          python nba_pbpstats_backfill.py \
            --out private_pbpstats \
            --start 2026-10-20 \
            --end 2026-11-29 \
            --batch "$BATCH" \
            --delay 5

      - name: Preserve validated historical data
        if: ${{ always() && steps.collect.outcome != 'skipped' }}
        run: |
          set -euo pipefail

          test -f private_pbpstats/manifest.json || exit 0

          git config user.name 'github-actions[bot]'
          git config user.email '41898282+github-actions[bot]@users.noreply.github.com'

          git add -- private_pbpstats/manifest.json

          if compgen -G 'private_pbpstats/days/*.json.gz' > /dev/null; then
            git add -- private_pbpstats/days/*.json.gz
          fi

          if ! git diff --cached --quiet; then
            git commit -m 'Checkpoint LOCKBOX ULTRA historical backfill'
            git push origin "HEAD:$GITHUB_REF_NAME"
          fi
