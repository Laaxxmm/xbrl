#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# XBRL CS Filing Tool — backup script
# Creates timestamped tar.gz of data/ (excluding uploads), keeps last 30.
# Usage: bash backup.sh
# ---------------------------------------------------------------------------
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKUP_DIR="$REPO_ROOT/data/backups"
DATA_DIR="$REPO_ROOT/data"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
BACKUP_FILE="$BACKUP_DIR/xbrl_backup_${TIMESTAMP}.tar.gz"
LOG_FILE="$BACKUP_DIR/backup.log"

mkdir -p "$BACKUP_DIR"

log_msg() {
    echo "[$(date -Iseconds)] $*" | tee -a "$LOG_FILE"
}

log_msg "Starting backup…"

# Create tar.gz of data/ excluding uploads, logs, and the backups dir itself
tar czf "$BACKUP_FILE" \
    --exclude="data/clients/*/filings/*/uploads" \
    --exclude="data/backups" \
    --exclude="data/clients/*/filings/*/review.json" \
    --exclude="data/clients/*/filings/*/generated.xml" \
    -C "$REPO_ROOT" \
    data/app.db data/taxonomy.db data/synonyms.json data/validator_rules.json data/profile_fields.json 2>/dev/null \
    || tar czf "$BACKUP_FILE" \
    --exclude="data/clients/*/filings/*/uploads" \
    --exclude="data/backups" \
    -C "$REPO_ROOT" data/ 2>/dev/null

SIZE=$(du -h "$BACKUP_FILE" | cut -f1)
log_msg "Backup created: $BACKUP_FILE ($SIZE)"

# Keep only the last 30 backups
cd "$BACKUP_DIR"
ls -t xbrl_backup_*.tar.gz 2>/dev/null | tail -n +31 | xargs -r rm --
REMAINING=$(ls xbrl_backup_*.tar.gz 2>/dev/null | wc -l)
log_msg "Cleanup complete. $REMAINING backups retained."

log_msg "Backup finished successfully."
