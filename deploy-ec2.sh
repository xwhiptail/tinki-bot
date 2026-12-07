#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$PROJECT_ROOT/scripts/remote-common.sh"

AI_SCOPE=""
if [[ "$#" == 1 && "${1:-}" == "--models-only" ]]; then
  AI_SCOPE=models
elif [[ "$#" == 1 && "${1:-}" == "--ai-only" ]]; then
  AI_SCOPE=ai
elif [[ "$#" != 0 ]]; then
  echo "Usage: ./deploy-ec2.sh [--models-only|--ai-only]" >&2
  exit 1
fi

REMOTE_NAME="origin"
LOCAL_COMMIT="$(git -C "$PROJECT_ROOT" rev-parse HEAD)"
REMOTE_URL="$(git -C "$PROJECT_ROOT" remote get-url "$REMOTE_NAME")"
GITHUB_COMMIT="$(git -C "$PROJECT_ROOT" ls-remote "$REMOTE_URL" refs/heads/main | awk '{print $1}')"

if [[ -z "$LOCAL_COMMIT" ]]; then
  echo "Unable to determine local git commit." >&2
  exit 1
fi

if [[ -z "$REMOTE_URL" || -z "$GITHUB_COMMIT" ]]; then
  echo "Unable to determine GitHub main commit from '$REMOTE_NAME'." >&2
  exit 1
fi

echo "Local HEAD:    ${LOCAL_COMMIT:0:7}"
echo "GitHub main:   ${GITHUB_COMMIT:0:7}"

if [[ "$LOCAL_COMMIT" != "$GITHUB_COMMIT" ]]; then
  echo "Local HEAD does not match GitHub main. Pull/push first so deploy matches GitHub." >&2
  exit 1
fi

if [[ -n "$AI_SCOPE" ]]; then
  : "${TINKI_EC2_INSTANCE_ID:?Set TINKI_EC2_INSTANCE_ID for the SSM model-only deployment}"
  MODEL_BASE="$(remote_bash <<EOF
set -e
latest="$REMOTE_REPO_DIR/.deploy-commit"
for marker in "$REMOTE_REPO_DIR/.deploy-model-commit" "$REMOTE_REPO_DIR/.deploy-ai-commit"; do
  if [ "\$marker" -nt "\$latest" ]; then latest="\$marker"; fi
done
cat "\$latest"
EOF
)"
  FEATURE_BASE="$(remote_bash <<EOF
set -e
if [ "$REMOTE_REPO_DIR/.deploy-ai-commit" -nt "$REMOTE_REPO_DIR/.deploy-commit" ]; then
  cat "$REMOTE_REPO_DIR/.deploy-ai-commit"
else
  cat "$REMOTE_REPO_DIR/.deploy-commit"
fi
EOF
)"
  exec python3 "$PROJECT_ROOT/scripts/deploy_openai_models.py" \
    --commit "$LOCAL_COMMIT" --base "$MODEL_BASE" --repo "$REMOTE_REPO_DIR" \
    --scope "$AI_SCOPE" --feature-base "$FEATURE_BASE" \
    --instance-id "$TINKI_EC2_INSTANCE_ID" --region "${TINKI_AWS_REGION:-us-east-1}"
fi

# Everything a release ships. Built from the commit with `git archive`, so
# uncommitted local edits are never deployed.
RELEASE_PATHS=(
  "deploy-ec2.sh"
  "deploy-ec2.ps1"
  "tinki-bot.py"
  "config.py"
  "README.md"
  "INSTALL.md"
  "CLAUDE.md"
  "AGENTS.md"
  "requirements.txt"
  "pytest.ini"
  ".env.example"
  ".gitignore"
  ".gitattributes"
  "utils"
  "cogs"
  "tests"
  "scripts"
  "media"
  "docs/internals.md"
)

DEPLOYED_COMMIT="$(remote_ssh "cat $(printf '%q' "$REMOTE_REPO_DIR/.deploy-commit") 2>/dev/null" || true)"
echo "Deployed now:  ${DEPLOYED_COMMIT:0:7}"

work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
git -C "$PROJECT_ROOT" archive --format=tar.gz -o "$work_dir/release.tar.gz" "$LOCAL_COMMIT" -- "${RELEASE_PATHS[@]}"
git -C "$PROJECT_ROOT" show "$LOCAL_COMMIT:scripts/remote-release.sh" > "$work_dir/remote-release.sh"

remote_tmp="$(remote_ssh 'mktemp -d')"
scp "${SSH_ARGS[@]}" -q "$work_dir/release.tar.gz" "$work_dir/remote-release.sh" "${SSH_TARGET}:${remote_tmp}/"

# Stages, tests, swaps, restarts, verifies, and rolls back on failure.
# See scripts/remote-release.sh.
set +e
remote_ssh "bash $(printf '%q' "$remote_tmp/remote-release.sh") $(printf '%q' "$remote_tmp/release.tar.gz") $(printf '%q' "$LOCAL_COMMIT")"
status=$?
set -e
remote_ssh "rm -rf $(printf '%q' "$remote_tmp")" || true
exit "$status"
