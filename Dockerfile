# Зеркало Docker Hub: на общем IP VPS Hub периодически отдаёт 429 Too Many
# Requests при сборке. Переопределить можно сборкой с
# --build-arg PYTHON_IMAGE=python:3.14-slim.
ARG PYTHON_IMAGE=mirror.gcr.io/library/python:3.14-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_DEBUG=0

WORKDIR /app

# PDF-счета: WeasyPrint использует Pango/Cairo, плюс шрифты с кириллицей.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
        libcairo2 libgdk-pixbuf-2.0-0 libfontconfig1 \
        fonts-dejavu-core fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Статика собирается в образ; media живёт в volume.
RUN python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["sh", "-c", "python manage.py migrate --noinput && gunicorn arendometr.wsgi:application --bind 0.0.0.0:8000 --workers ${GUNICORN_WORKERS:-3} --timeout 60 --access-logfile -"]
