# The app. For production, replace the tag with a digest: python:3.12-slim@sha256:...
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 KPI_MODE=production
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py alembic.ini ./
COPY .streamlit/config.toml .streamlit/config.toml
COPY kpi_studio kpi_studio
COPY migrations migrations
COPY monaco_editor/__init__.py monaco_editor/__init__.py
COPY monaco_editor/static monaco_editor/static
USER 10001
EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
