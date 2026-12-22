FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AME_SERVER_CONFIG=/etc/ame-ai-review/server.json

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 ame-review

WORKDIR /app
COPY . /app
RUN pip install . \
    && mkdir -p /var/lib/ame-ai-review /etc/ame-ai-review \
    && chown -R ame-review:ame-review /var/lib/ame-ai-review

USER ame-review
VOLUME ["/var/lib/ame-ai-review", "/etc/ame-ai-review"]
EXPOSE 8790

ENTRYPOINT ["ame-ai-reviewer"]
CMD ["serve", "--config", "/etc/ame-ai-review/server.json"]
