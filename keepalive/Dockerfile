FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY app/keepalive.py /app/keepalive.py

USER 65534:65534

ENTRYPOINT ["python", "/app/keepalive.py"]
