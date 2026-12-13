# Group 8 trip agent: Streamlit UI + LangGraph + two MCP servers in one container.
# The app starts the MCP servers once per instance on 127.0.0.1 (agent/mcp_pool.py); only $PORT is exposed.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    TRIP_AGENT_STATE_DIR=/tmp/trip-agent/state \
    TRIP_AGENT_LOG_DIR=/tmp/trip-agent/logs \
    PORT=8080

WORKDIR /app
# Install from the lock file when it exists (pinned, reproducible), else from requirements.txt.
COPY requirements*.txt ./
RUN if [ -f requirements.lock.txt ]; then pip install -r requirements.lock.txt; else pip install -r requirements.txt; fi

COPY . .
ARG GIT_SHA=dev
ENV GIT_SHA=${GIT_SHA}

# Fail the build if the offline tests do not pass (no key or network needed).
RUN python tests/offline/run_all.py \
    && python tests/test_mcp_http.py > /dev/null

RUN useradd --create-home app && mkdir -p /tmp/trip-agent && chown -R app /tmp/trip-agent
USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/_stcore/health', timeout=4)"
CMD streamlit run app.py --server.port=${PORT} --server.address=0.0.0.0 --server.headless=true \
    --browser.gatherUsageStats=false --server.enableXsrfProtection=true
