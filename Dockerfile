FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
RUN mkdir -p /data
COPY bot.py ./
COPY mini_app ./mini_app

ENV WEBAPP_PORT=8080
ENV DB_PATH=/data/events.sqlite3
EXPOSE 8080

CMD ["python", "bot.py"]
