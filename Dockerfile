FROM python:3.12-slim
WORKDIR /app
RUN mkdir /data && chown 10001:10001 /data
COPY ledger.py studio.py studio.html ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8081
HEALTHCHECK --interval=5s --timeout=3s --retries=5 CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8081/', timeout=2).close()"]
CMD ["python", "-c", "from studio import studio; studio('/data/studio.db', host='0.0.0.0').serve_forever()"]
