#!/usr/bin/env bash
set -euo pipefail

# Strip accidental sip:/sips: URI scheme from LIVEKIT_SIP_DOMAIN if present
if [ -n "${LIVEKIT_SIP_DOMAIN:-}" ]; then
    LIVEKIT_SIP_DOMAIN="${LIVEKIT_SIP_DOMAIN#sip:}"
    LIVEKIT_SIP_DOMAIN="${LIVEKIT_SIP_DOMAIN#sips:}"
    export LIVEKIT_SIP_DOMAIN
fi

# Conditionally inject external NAT addresses when ASTERISK_PUBLIC_IP is set and not 0.0.0.0
if [ -n "${ASTERISK_PUBLIC_IP:-}" ] && [ "${ASTERISK_PUBLIC_IP}" != "0.0.0.0" ]; then
    export EXTERNAL_MEDIA_LINE="external_media_address=${ASTERISK_PUBLIC_IP}"
    export EXTERNAL_SIGNALING_LINE="external_signaling_address=${ASTERISK_PUBLIC_IP}"
else
    export EXTERNAL_MEDIA_LINE="; external_media_address not set (local/LAN mode)"
    export EXTERNAL_SIGNALING_LINE="; external_signaling_address not set (local/LAN mode)"
fi

# Explicit variable list so Asterisk dialplan variables (${EXTEN}, ${ARG1}, etc.) are preserved
ENVSUBST_VARS='${ASTERISK_PUBLIC_IP} ${EXTERNAL_MEDIA_LINE} ${EXTERNAL_SIGNALING_LINE} ${EXT_1001_PASSWORD} ${EXT_1002_PASSWORD} ${LIVEKIT_SIP_DOMAIN} ${LIVEKIT_SIP_USERNAME} ${LIVEKIT_SIP_PASSWORD} ${LIVEKIT_DISPATCH_DID}'

for tpl in /etc/asterisk/templates/*.conf.template; do
    [ -e "$tpl" ] || continue
    filename="$(basename "$tpl" .template)"
    envsubst "$ENVSUBST_VARS" < "$tpl" > "/etc/asterisk/${filename}"
    chown asterisk:asterisk "/etc/asterisk/${filename}"
done

exec asterisk -f -vvv
