FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend:/app/scripts

RUN useradd --create-home --uid 1000 appuser

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY scripts /app/scripts

USER 1000

EXPOSE 10000

# In Step 3 (voice spike), set APP_MODULE=voice_test:app on Render.
# In Step 15 (full app), this defaults to app.main:app.
CMD ["sh", "-c", "uvicorn ${APP_MODULE:-app.main:app} --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
