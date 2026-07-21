FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir flask

COPY email_dispatcher_app.py .

ENV DATA_DIR=/app/dados

# config.json e sent_log.sqlite ficam nesse volume, pra sobreviver a
# reinicializações do container (ver docker-compose.yml)
VOLUME ["/app/dados"]

EXPOSE 5000

CMD ["python", "email_dispatcher_app.py"]
