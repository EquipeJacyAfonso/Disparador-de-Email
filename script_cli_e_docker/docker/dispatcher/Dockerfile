FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY send_emails.py .

# Contatos, template e config são montados via volume no docker-compose
# (não copiados na imagem, pra poder trocar sem rebuildar)

ENTRYPOINT ["python", "send_emails.py"]
CMD ["--config", "/app/config.env"]
