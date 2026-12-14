FROM python:3.12-slim
WORKDIR /app
# btcli 11 ships inside bittensor 11 (publisher RaoFoundation). 11.3.2 is the version tested against SN47.
RUN pip install --no-cache-dir "bittensor==11.3.2"
COPY pyproject.toml README.md ./
COPY sn47im ./sn47im
COPY data ./data
COPY scripts ./scripts
RUN pip install --no-cache-dir -e .
# wallets are mounted read-only at /root/.bittensor/wallets; keys come from .env
ENTRYPOINT ["sn47"]
CMD ["doctor"]
