FROM python:3.12-slim
WORKDIR /srv/server
COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/*.py ./
COPY web /srv/web
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
