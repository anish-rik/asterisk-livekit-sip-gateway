# asterisk-livekit-sip-gateway

Asterisk PJSIP (`chan_pjsip` only) gateway bridging local SIP softphone extensions to **LiveKit Cloud AI voice agents** with custom `X-` header metadata injection (`PJSIP_HEADER`), `headers_to_attributes` mapping, and **RFC 3515 `SIP REFER`** cold-transfer escalation (`__TRANSFER_CONTEXT=from-livekit-transfer`), with live `sngrep` / `tcpdump` packet capture and Docker/WSL2-safe port mapping.

---

## 1. Architecture Overview & Call Flow

```mermaid
sequenceDiagram
    participant U as Softphone (Ext 1001)
    participant A as Asterisk PJSIP Gateway
    participant L as LiveKit Cloud SIP
    participant G as LiveKit AI Agent (agent.py)
    participant H as Softphone (Ext 1002)

    U->>A: INVITE 500 (UDP :5061)
    A-->>U: 200 OK (Answer + __TRANSFER_CONTEXT=from-livekit-transfer)
    A->>L: INVITE DID (TCP :5060, X-Customer-Tier: Enterprise, X-Orig-Caller: 1001)
    L->>G: Dispatch Room (attributes mapped via headers_to_attributes)
    G-->>U: Personalized Greeting (Deepgram STT/TTS + Gemini/Groq/OpenAI LLM)
    U->>G: "Transfer me to a human specialist"
    G->>L: TransferSIPParticipantRequest (sip:1002@ASTERISK_PUBLIC_IP:5060)
    L->>A: SIP REFER (Refer-To: <sip:1002@...>)
    A-->>L: 202 Accepted
    A->>H: INVITE 1002 (from-livekit-transfer, UDP :5061)
    H-->>A: 200 OK
    A->>L: NOTIFY (200 OK sipfrag)
    L->>A: BYE
    Note over U,H: Direct bridged audio between 1001 and 1002
```

### Key Design Choices
- **Split PJSIP Transports (`pjsip.conf.template`):**
  - `transport-tcp` (`0.0.0.0:5060`, `symmetric_transport=yes`) for `livekit-trunk`, allowing LiveKit's in-dialog `SIP REFER` to return over the established TCP socket even behind NAT/CGNAT.
  - `transport-udp-lan` (`0.0.0.0:5061`) for local softphones (`1001`, `1002`), advertising `ASTERISK_LAN_IP` so local SIP `ACK` and RTP never hairpin through the public IP.
- **No Inbound Trunk Auth Challenge:** `livekit-trunk` sets `outbound_auth=livekit-auth` only (no inbound `auth=`), so Asterisk accepts LiveKit's `SIP REFER` with `202 Accepted` instead of challenging with `401 Unauthorized`.
- **Transfer Context Routing (`extensions.conf.template`):** Extension `500` sets `Set(__TRANSFER_CONTEXT=from-livekit-transfer)` before dialing `livekit-trunk`, routing incoming `SIP REFER` targets to `[from-livekit-transfer]` (`1002` + `i` fallback).

### Repository Structure

```text
asterisk-livekit-sip-gateway/
├── .env.example
├── .gitignore
├── LICENSE
├── README.md
├── docker-compose.yml
├── asterisk/
│   ├── Dockerfile
│   ├── entrypoint.sh
│   ├── extensions.conf.template
│   ├── logger.conf
│   ├── modules.conf
│   ├── pjsip.conf.template
│   └── rtp.conf
└── agent/
    ├── agent.py
    └── requirements.txt
```

---

## 2. Environment Setup & Docker Startup

### 2.1 Configure `.env`

Copy `.env.example` to `.env` and fill in your values (never commit `.env`):

```bash
cp .env.example .env
```

Required variables in `.env`:
- `ASTERISK_PUBLIC_IP`: Public IPv4 address of your Asterisk host (used for `transport-udp` NAT traversal and `TransferSIPParticipantRequest` target).
- `ASTERISK_LAN_IP`: LAN IPv4 address of your Docker host (e.g. `192.168.0.120`), used by `transport-udp-lan` on port `5061/udp` for local softphones.
- `EXT_1001_PASSWORD` / `EXT_1002_PASSWORD`: Passwords for softphone extensions `1001` and `1002`.
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`: Your LiveKit Cloud project credentials.
- `LIVEKIT_SIP_DOMAIN`, `LIVEKIT_SIP_USERNAME`, `LIVEKIT_SIP_PASSWORD`, `LIVEKIT_DISPATCH_DID`: Your LiveKit Cloud SIP trunk details (`LIVEKIT_SIP_DOMAIN` without `sip:`; `entrypoint.sh` strips any accidental scheme prefix).
- `DEEPGRAM_API_KEY`: Used for both Deepgram STT (`nova-2`) and Deepgram TTS.
- LLM key (provide one): `GEMINI_API_KEY` (default `gemini-3.5-flash-lite`), `GROQ_API_KEY` (`llama-3.3-70b-versatile`), or `OPENAI_API_KEY` (`gpt-4o-mini`).

### 2.2 Build & Start Asterisk Gateway

> **Note (Docker Desktop / WSL2):** `docker-compose.yml` explicitly maps `5060:5060/udp`, `5061:5061/udp`, and `10000-10100:10000-10100/udp` instead of `network_mode: host` to avoid WSL2 NAT routing issues.
> On Windows, allow inbound UDP ports `5060`, `5061`, and `10000-10100` in Windows Defender Firewall (Administrator PowerShell):
> ```powershell
> netsh advfirewall firewall add rule name="Asterisk SIP RTP" dir=in action=allow protocol=UDP localport=5060,5061,10000-10100
> ```

```bash
docker compose build
docker compose up -d
```

Verify PJSIP transports, endpoints, and dialplan loaded cleanly:

```bash
docker exec asterisk-gateway asterisk -rx "pjsip show transports"
docker exec asterisk-gateway asterisk -rx "pjsip show endpoints"
docker exec asterisk-gateway asterisk -rx "dialplan show from-internal"
docker exec asterisk-gateway asterisk -rx "dialplan show from-livekit-transfer"
docker exec asterisk-gateway asterisk -rx "dialplan show add-sip-headers"
```

### 2.3 Run the LiveKit AI Voice Agent

```powershell
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

pip install -r agent/requirements.txt
python agent/agent.py dev
```

*(On Windows, if you see OpenTelemetry SSL retry logs when exporting traces, prefix with `$env:OTEL_SDK_DISABLED="true"`.)*

---

## 3. LiveKit Cloud Inbound Trunk & Dispatch Rule JSON

Configure your LiveKit Cloud SIP Inbound Trunk and Dispatch Rule using the LiveKit CLI (`lk sip ...`) or LiveKit Cloud Dashboard.

### 3.1 Inbound Trunk (`inbound-trunk.json`)

The `"headers_to_attributes": { "X-": "" }` setting maps any SIP `X-*` header (such as `X-Customer-Tier` and `X-Orig-Caller`) directly onto the LiveKit SIP participant's `attributes` dictionary:

```json
{
  "trunk": {
    "name": "asterisk-inbound-trunk",
    "numbers": [
      "+15550100500"
    ],
    "allowed_addresses": [],
    "auth_username": "<LIVEKIT_SIP_USERNAME>",
    "auth_password": "<LIVEKIT_SIP_PASSWORD>",
    "headers_to_attributes": {
      "X-": ""
    }
  }
}
```

Create the trunk:

```bash
lk sip inbound create inbound-trunk.json
```

### 3.2 Dispatch Rule (`dispatch-rule.json`)

Route each incoming SIP call into an individual room (e.g., `sip-call-_1001_<id>`):

```json
{
  "name": "asterisk-ai-agent-dispatch",
  "trunk_ids": [
    "<INBOUND_TRUNK_ID>"
  ],
  "rule": {
    "dispatchRuleIndividual": {
      "roomPrefix": "sip-call-"
    }
  }
}
```

Create the dispatch rule:

```bash
lk sip dispatch create dispatch-rule.json
```

---

## 4. Softphone Registration (MicroSIP / Zoiper / Linphone)

Register both softphones against your Asterisk LAN transport (`<ASTERISK_LAN_IP>:5061`, UDP):

### Extension `1001` (Caller — e.g. MicroSIP or Zoiper)
- **SIP Server / Domain:** `<ASTERISK_LAN_IP>:5061`
- **Username / Auth ID:** `1001`
- **Password:** `<EXT_1001_PASSWORD>`
- **Transport:** `UDP`
- **Codecs:** `PCMU (G.711 u-law)`, `PCMA (G.711 A-law)`, `Opus`
- **DTMF:** `RFC 2833 / RFC 4733`

### Extension `1002` (Human Escalation Target — e.g. MicroSIP Portable or Linphone)
- **SIP Server / Domain:** `<ASTERISK_LAN_IP>:5061`
- **Username / Auth ID:** `1002`
- **Password:** `<EXT_1002_PASSWORD>`
- **Transport:** `UDP`
- **Codecs:** `PCMU (G.711 u-law)`, `PCMA (G.711 A-law)`, `Opus`

Confirm both endpoints show `Avail` in Asterisk:

```bash
docker exec asterisk-gateway asterisk -rx "pjsip show contacts"
```

---

## 5. End-to-End Verification & `sngrep` SIP Ladder Capture

### 5.1 Start Live `sngrep` Capture

Open an interactive `sngrep` session inside the running container:

```bash
docker exec -it asterisk-gateway sngrep
```

*(Alternatively, capture directly to a `.pcap` file with `tcpdump`:)*

```bash
docker exec -d asterisk-gateway tcpdump -i any -s 0 -w /tmp/sip_call.pcap "port 5060 or port 5061"
```

### 5.2 Execute Test Call

1. From **`1001`**, dial **`500`**.
2. Verify the LiveKit AI agent greets you with your caller ID and tier.
3. Say: *"Transfer me to a human specialist."* (and stay on the line).
4. Verify **`1002`** rings, answer it, and confirm audio bridges cleanly between `1001` and `1002`.

### 5.3 Verify SIP Ladder & Export `.pcap`

In `sngrep`, select the call dialog (`Enter`) and confirm:
1. **Outbound `INVITE`** from Asterisk to `${LIVEKIT_SIP_DOMAIN}` contains:
   - `X-Customer-Tier: Enterprise`
   - `X-Orig-Caller: 1001`
2. **Inbound `SIP REFER`** from LiveKit to Asterisk contains:
   - `Refer-To: <sip:1002@<ASTERISK_PUBLIC_IP>:5060>`
   - Asterisk responds **`202 Accepted`** (no `401 Unauthorized` challenge because `livekit-trunk` omits inbound `auth=`).
3. **Escalation & Teardown**:
   - Asterisk sends **`INVITE 1002`** to extension `1002` (`from-livekit-transfer` context).
   - Asterisk sends **`NOTIFY`** (`Event: refer`, body `SIP/2.0 200 OK` sipfrag) back to LiveKit.
   - LiveKit sends **`BYE`** to close the AI agent's SIP leg.

Press `F2` in `sngrep` to save the call flow as a `.pcap` file inside the container, then copy it to your host if needed (`*.pcap` is excluded in `.gitignore`):

```bash
docker cp asterisk-gateway:/<filename>.pcap ./<filename>.pcap
```
