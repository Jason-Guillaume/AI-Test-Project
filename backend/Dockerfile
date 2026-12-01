FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 -i "${PIP_INDEX_URL}" -r requirements.txt

COPY . .
COPY docker-entrypoint.sh /usr/local/bin/testplatform-entrypoint
RUN chmod +x /usr/local/bin/testplatform-entrypoint

EXPOSE 8001
ENTRYPOINT ["/usr/local/bin/testplatform-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
