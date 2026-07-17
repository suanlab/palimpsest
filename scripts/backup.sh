#!/usr/bin/env bash
# Palimpsest backup helper.
#
# WHAT THIS BACKS UP
#   1. Processed research artifacts (data/processed/**) — the F1/F2 results,
#      Track 1/2/3 JSON+TSV, retraction analysis, field panels. Small (~180 MB),
#      not all in git. The huge REPRODUCIBLE bulk-import staging dirs
#      (graph/ 323 GB, neo4j_csv/ 180 GB, neo4j_import/ 104 GB) are excluded —
#      backing them up would be a ~600 GB no-op since they regenerate from the
#      parquet sources.
#   2. Submission manuscripts + figures (docs/submissions/**).
#   3. Neo4j indexes definition + service/deploy config.
#   These are timestamped into a single tarball.
#
# WHAT THIS DELIBERATELY DOES NOT BACK UP BY DEFAULT
#   The 370 GB Neo4j store (data/neo4j/data). It is fully REPRODUCIBLE from
#   data/*.parquet + scripts/prepare_neo4j_import.py + run_neo4j_bulk_import.sh,
#   so the parquet files are the real source-of-truth backup. A full store
#   snapshot needs the DB offline (Community edition has no online backup) and
#   is only worth it to avoid a ~multi-hour re-import. Pass --full to opt in.
#
# TARGET
#   Defaults to ./backups (local, 667 GB free). Override with PALIMPSEST_BACKUP_DIR.
#   To use the NAS (/mnt/nas/research_backup, 6.6 TB free) it must first be made
#   writable by this user — it is currently owned by uid 1026:
#     sudo chown -R "$(id -u):$(id -g)" /mnt/nas/research_backup
#   then run:  PALIMPSEST_BACKUP_DIR=/mnt/nas/research_backup scripts/backup.sh
#
# CRON (daily 04:00, keep 14 days — install yourself, see prune note below):
#   0 4 * * * cd /home/suan/Projects/research && PALIMPSEST_BACKUP_DIR=/mnt/nas/research_backup scripts/backup.sh >> /tmp/palimpsest_backup.log 2>&1
#
# Usage:
#   scripts/backup.sh              # artifacts + config tarball
#   scripts/backup.sh --full       # also dump the Neo4j store (STOPS the DB!)

set -euo pipefail

cd "$(dirname "$0")/.."
REPO_ROOT="$(pwd)"

BACKUP_DIR="${PALIMPSEST_BACKUP_DIR:-${REPO_ROOT}/backups}"
STAMP="$(date +%Y%m%d_%H%M%S)"
RETAIN_DAYS="${PALIMPSEST_BACKUP_RETAIN_DAYS:-14}"
FULL=0
[[ "${1:-}" == "--full" ]] && FULL=1

mkdir -p "${BACKUP_DIR}"

echo "[backup] target: ${BACKUP_DIR}"

# ---- 1. Artifacts + config tarball (always) --------------------------------
ARTIFACT_TAR="${BACKUP_DIR}/palimpsest_artifacts_${STAMP}.tar.gz"
echo "[backup] archiving processed artifacts + submissions + config ..."
# Exclude the multi-hundred-GB reproducible bulk-import staging dirs.
tar \
    --exclude='data/processed/graph' \
    --exclude='data/processed/neo4j_csv' \
    --exclude='data/processed/neo4j_import' \
    --exclude='*/build/*' \
    -czf "${ARTIFACT_TAR}" \
    data/processed \
    docs/submissions \
    deploy \
    scripts/ensure_neo4j_indexes.py \
    2>/dev/null || true
echo "[backup] wrote $(du -h "${ARTIFACT_TAR}" | cut -f1) -> ${ARTIFACT_TAR}"

# ---- 2. Optional full Neo4j store dump (--full) ----------------------------
if [[ "${FULL}" == "1" ]]; then
  echo "[backup] --full: dumping Neo4j store (this STOPS the container briefly)"
  DUMP_DIR="${BACKUP_DIR}/neo4j_dump_${STAMP}"
  mkdir -p "${DUMP_DIR}"
  echo "[backup] stopping research-neo4j ..."
  docker stop research-neo4j
  # neo4j-admin runs offline inside a throwaway container against the volume.
  docker run --rm \
    -v "${REPO_ROOT}/data/neo4j/data:/data" \
    -v "${DUMP_DIR}:/dump" \
    neo4j:5-community \
    neo4j-admin database dump neo4j --to-path=/dump || true
  echo "[backup] restarting research-neo4j ..."
  docker start research-neo4j
  echo "[backup] dump at ${DUMP_DIR} ($(du -sh "${DUMP_DIR}" | cut -f1))"
fi

# ---- 3. Prune old artifact tarballs ----------------------------------------
echo "[backup] pruning artifact tarballs older than ${RETAIN_DAYS} days ..."
find "${BACKUP_DIR}" -maxdepth 1 -name 'palimpsest_artifacts_*.tar.gz' \
    -mtime "+${RETAIN_DAYS}" -print -delete 2>/dev/null || true

echo "[backup] done."
