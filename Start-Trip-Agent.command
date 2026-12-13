#!/bin/zsh
set -eu
cd "${0:A:h}"

# Local trip files are available only to this single-user loopback server.
export TRIP_AGENT_LOCAL=1 MCP_TRANSPORT=stdio
export LOG_USER_TEXT=off

echo "Trip agent · http://127.0.0.1:8501"
echo "Keep this window open. Press Ctrl+C to stop."
exec .venv/bin/python -m streamlit run app.py \
    --server.address=127.0.0.1 --server.port=8501 \
    --browser.serverAddress=127.0.0.1 --browser.gatherUsageStats=false \
    --server.headless=false --server.showEmailPrompt=false \
    --server.fileWatcherType=poll
