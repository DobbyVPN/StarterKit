FROM debian:bookworm-slim
COPY --from=python:3.12-alpine /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get -o Acquire::ForceIPv4=true update && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::ForceIPv4=true install -y --no-install-recommends \
    firefox-esr xvfb fonts-dejavu-core ca-certificates python3 python3-cryptography \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 viewer
USER 10001:10001
ENV LANG=C.UTF-8
ENTRYPOINT ["python3","-B","-u"]
