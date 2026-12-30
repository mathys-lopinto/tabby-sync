# syntax=docker/dockerfile:1.7

############################
# Stage 1: build wheels
############################
FROM python:3.15-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1

RUN pip install poetry==2.3.4 poetry-plugin-export==1.10.0

WORKDIR /build
COPY backend/pyproject.toml backend/poetry.lock ./

# Export the locked deps (with their hashes from poetry.lock) and install
# them into a relocatable venv. --require-hashes makes pip refuse any
# artifact that does not match the lock file.
RUN python -m venv /venv \
    && /venv/bin/pip install --upgrade pip \
    && poetry export --only main -f requirements.txt -o requirements.txt \
    && /venv/bin/pip install --require-hashes -r requirements.txt


############################
# Stage 2: runtime
############################
FROM python:3.15-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/venv/bin:$PATH" \
    PORT=80

COPY --from=builder /venv /venv

WORKDIR /app
COPY backend/ /app/

# collectstatic only needs the settings to load: give it a throwaway key,
# since the app refuses to start with a missing one. The real key comes
# from the environment at run time.
RUN chmod +x /app/start.sh /app/manage.sh \
    && DJANGO_SECRET_KEY=collectstatic-build-only /venv/bin/python manage.py collectstatic --noinput

EXPOSE 80
CMD ["/app/start.sh"]
