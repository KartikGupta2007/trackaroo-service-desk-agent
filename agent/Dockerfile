FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY service_desk ./service_desk
ENV PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
USER nobody
CMD ["sh", "-c", "exec uvicorn service_desk.app:app --host 0.0.0.0 --port ${PORT}"]
