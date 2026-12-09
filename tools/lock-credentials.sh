#!/bin/sh
# Lock credentials.json so real Google keys are never committed.
#  - skip-worktree: git ignores local changes to the tracked dummy file
#  - pre-commit hook: refuses any commit that stages a real key
# Run once after cloning.  Use --unlock to undo the skip-worktree flag.
set -e
cd "$(git rev-parse --show-toplevel)"

if [ "$1" = "--unlock" ]; then
    git update-index --no-skip-worktree credentials.json
    echo "credentials.json unlocked (changes are visible to git again). Re-lock when done!"
    exit 0
fi

git update-index --skip-worktree credentials.json

hook="$(git rev-parse --git-path hooks)/pre-commit"
if [ -e "$hook" ] && ! grep -q "wittsheet-credentials-guard" "$hook"; then
    echo "WARNING: $hook exists and was not created by this script; not replacing it." >&2
else
    cat > "$hook" <<'HOOK'
#!/bin/sh
# wittsheet-credentials-guard
if git diff --cached --name-only | grep -qx 'credentials.json'; then
    if ! git show :credentials.json | grep -q 'REPLACE_ME'; then
        echo "pre-commit: refusing to commit credentials.json containing real credentials." >&2
        echo "Run: git restore --staged credentials.json" >&2
        exit 1
    fi
fi
HOOK
    chmod +x "$hook"
fi

echo "credentials.json locked:"
git ls-files -v credentials.json   # 'S' prefix = skip-worktree
