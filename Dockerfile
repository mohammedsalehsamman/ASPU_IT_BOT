FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Damascus

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# مستخدم عادي بدون صلاحيات root
RUN useradd --create-home --uid 10001 botuser \
    && mkdir -p /app/data \
    && chown botuser:botuser /app/data

COPY --chown=root:root bot ./bot

USER botuser

CMD ["python", "-m", "bot.main"]
