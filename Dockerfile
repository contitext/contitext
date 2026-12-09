FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /app/src
USER 10001
EXPOSE 8000
ENTRYPOINT ["contitext"]
CMD ["server", "run", "--host", "0.0.0.0", "--port", "8000"]
