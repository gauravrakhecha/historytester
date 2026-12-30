# syntax=docker/dockerfile:1
# QuantDesk Streamlit runtime. Python matches pyproject.toml requires-python (>=3.11);
# 3.12 is the version used by the project's own audit runs.

FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential gcc g++ \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY docker/requirements.lock /build/requirements.lock

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
# pandas-ta 0.4.71b0 pins numba==0.61.2, while vectorbt 1.2.3 needs numba>=0.66.
# The lock is a complete freeze, so install with --no-deps after pinning both.
RUN pip install --upgrade pip \
    && pip install --no-deps -r /build/requirements.lock \
    && python -c "import vectorbt, pandas_ta; print('vectorbt', vectorbt.__version__)"


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    HOME="/home/quantdesk" \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    QUANTDESK_USERDATA=/app/userdata \
    QUANTDESK_DATA_DIR=/app/userdata/data \
    QUANTDESK_DATALAKE_DIR=/app/userdata/datalake \
    MODULAR_DB_FILE=/app/userdata/quantdesk_data.db

# libgomp1 is required at runtime by scikit-learn / xgboost wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin quantdesk

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY app_main.py pyproject.toml README.md LICENSE ./
COPY quantdesk ./quantdesk
COPY docker/entrypoint.py docker/seed_defaults.py ./docker/

# Confirm the vendored OpenAlgo Charts bundle is present. .dockerignore must
# not drop quantdesk/viz/assets/openalgo-charts/dist/.
RUN test -f /app/quantdesk/viz/assets/openalgo-charts/dist/openalgo-charts.standalone.js \
    && mkdir -p /app/userdata \
    && chown -R quantdesk:quantdesk /app /home/quantdesk

USER quantdesk
EXPOSE 8501

HEALTHCHECK --interval=15s --timeout=5s --start-period=45s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)"

ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
CMD ["streamlit", "run", "app_main.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
