FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CONTITEXT_INSTALL_METHOD=oci
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app
WORKDIR /app
COPY pyproject.toml build_backend.py README.md LICENSE NOTICE ./
COPY src ./src
COPY integrations/PROJECT-CONTEXT-PROTOCOL.md ./integrations/PROJECT-CONTEXT-PROTOCOL.md
RUN pip install --no-cache-dir .
USER app
EXPOSE 8000
CMD ["contitext", "serve", "--host", "0.0.0.0"]
