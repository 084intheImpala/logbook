FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY docs/ ./docs/

RUN mkdir -p uploads

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
