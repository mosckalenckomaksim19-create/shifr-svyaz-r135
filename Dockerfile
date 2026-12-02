FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir 'psycopg[binary]==3.2.9'
COPY server.py release_server.py /app/
COPY web /app/web
USER 10001:10001
CMD ["python", "release_server.py", "--host", "0.0.0.0"]
