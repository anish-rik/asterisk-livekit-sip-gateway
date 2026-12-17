FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    asterisk \
    sngrep \
    tcpdump \
    iproute2 \
    net-tools \
    gettext-base \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Ensure legacy chan_sip is not loaded if present
RUN rm -f /usr/lib/x86_64-linux-gnu/asterisk/modules/chan_sip.so \
          /usr/lib/aarch64-linux-gnu/asterisk/modules/chan_sip.so || true

RUN mkdir -p /etc/asterisk/templates

COPY modules.conf /etc/asterisk/modules.conf
COPY rtp.conf /etc/asterisk/rtp.conf
COPY logger.conf /etc/asterisk/logger.conf
COPY *.conf.template /etc/asterisk/templates/
COPY entrypoint.sh /entrypoint.sh

# Normalize line endings in case of Windows CRLF checkout
RUN sed -i 's/\r$//' /entrypoint.sh /etc/asterisk/*.conf /etc/asterisk/templates/*.conf.template && \
    chmod +x /entrypoint.sh && \
    chown -R asterisk:asterisk /etc/asterisk /var/lib/asterisk /var/log/asterisk /var/spool/asterisk

EXPOSE 5060/udp
EXPOSE 5061/udp
EXPOSE 10000-10100/udp

ENTRYPOINT ["/entrypoint.sh"]
