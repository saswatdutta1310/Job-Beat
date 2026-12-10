FROM python:3.12-slim
WORKDIR /srv
COPY server/pyproject.toml ./
COPY server/app ./app
RUN pip install --no-cache-dir .
# TODO(AGY): add a node build stage that builds web/ into /srv/web/dist
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
