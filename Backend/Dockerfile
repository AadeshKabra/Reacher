# Reacher backend for Render (or any Docker host). Build context: Backend/.
#   docker build -t reacher-api Backend
#   docker run -p 8000:8000 --env-file Backend/.env -e LLM_PROVIDER=groq reacher-api
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as a normal user, not root.
RUN useradd --create-home reacher && chown -R reacher /app
USER reacher

# Render sets PORT (10000 by default); 8000 elsewhere. One worker: the free instance has 512 MB.
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
