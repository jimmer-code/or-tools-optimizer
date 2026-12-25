FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    ACTOR_WEB_SERVER_PORT=8080 \
    PORT=8080

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home /app app

COPY pyproject.toml README.md LICENSE ./
COPY .actor ./.actor
COPY src ./src

RUN pip install --upgrade pip \
    && pip install . \
    && chown -R app:app /app

USER app

EXPOSE 8080

CMD ["python", "-m", "or_tools_optimizer"]
