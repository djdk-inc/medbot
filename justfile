setup:
    git config user.name djdk-inc
    git config user.email 5825474+djdk-inc@users.noreply.github.com
    git remote set-head origin --auto
    uv sync --locked
    uv run --frozen python scripts/setup.py
