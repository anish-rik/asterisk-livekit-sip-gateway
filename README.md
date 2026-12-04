# asterisk-livekit-sip-gateway

Asterisk PJSIP (`chan_pjsip` only) gateway bridging legacy SIP softphone extensions to **LiveKit Cloud AI voice agents** with custom `X-` header metadata injection (`PJSIP_HEADER`), `headers_to_attributes` mapping, and **RFC 3515 `SIP REFER`** cold-transfer escalation handled by Asterisk core transfer (`PJSIP_TRANSFER_HANDLING()=core`), with live `sngrep` packet capture and Docker/WSL2-safe port mapping.

---

## 1. Architecture Overview & Call Flow

```mermaid
sequenceDiagram
    participant U as Zoiper (Ext 1001)
    participant A as Asterisk PJSIP Gateway
    participant L as LiveKit Cloud SIP
    participant G as LiveKit AI Agent (agent.py)
    participant H as Linphone (Ext 1002)

    U->>A: INVITE 500
    A-->>U: 200 OK (Answer + PJSIP_TRANSFER_HANDLING=core)
    A->>L: INVITE DID (X-Customer-Tier: Enterprise, X-Orig-Caller: 1001)
    L->>G: Dispatch Room (attributes mapped via headers_to_attributes)
    G-->>U: Personalized Greeting via LiveKit RTP
    U->>G: "Transfer me to a human specialist"
    G->>L: TransferSIPParticipantRequest (sip:1002@ASTERISK_PUBLIC_IP:5060)
    L->>A: SIP REFER (Refer-To: <sip:1002@...>)
    A-->>L: 202 Accepted
    A->>H: INVITE 1002 (from-livekit-transfer)
    H-->>A: 200 OK
    A->>L: NOTIFY (200 OK sipfrag)
    L->>A: BYE
    Note over U,H: Direct bridged audio between 1001 and 1002
```

### Repository Structure

```text
asterisk-livekit-sip-gateway/
├── .env.example
├── .gitignore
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

Copy `.env.example` to `.env` and fill in your credentials and public IP (never commit `.env`):

```bash
cp .env.example .env
```

Required variables in `.env`:
- `ASTERISK_PUBLIC_IP`: Public IPv4 address of your Asterisk host (leave empty or `0.0.0.0` for local-only LAN testing).
- `EXT_1001_PASSWORD` / `EXT_1002_PASSWORD`: Passwords for softphone extensions `1001` and `1002`.
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`: Your LiveKit Cloud project credentials.
- `LIVEKIT_SIP_DOMAIN`, `LIVEKIT_SIP_USERNAME`, `LIVEKIT_SIP_PASSWORD`, `LIVEKIT_DISPATCH_DID`: Your LiveKit Cloud SIP trunk details.
- `DEEPGRAM_API_KEY`, `OPENAI_API_KEY`: API keys for the voice AI pipeline.

### 2.2 Build & Start Asterisk Gateway

> **Note (Docker Desktop / WSL2):** `docker-compose.yml` explicitly maps `5060:5060/udp` and `10000-10100:10000-10100/udp` instead of `network_mode: host` to avoid WSL2 NAT routing issues. Ensure UDP ports `5060` and `10000-10100` are forwarded/open on your firewall.

```bash
docker compose build
docker compose up -d
```

Verify PJSIP endpoints and dialplan loaded cleanly:

```bash
docker exec asterisk-gateway asterisk -rx "pjsip show endpoints"
docker exec asterisk-gateway asterisk -rx "dialplan show from-internal"
docker exec asterisk-gateway asterisk -rx "dialplan show from-livekit-transfer"
docker exec asterisk-gateway asterisk -rx "dialplan show add-sip-headers"
```

### 2.3 Run the LiveKit AI Voice Agent

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

pip install -r agent/requirements.txt
python agent/agent.py dev
```

---

## 3. LiveKit Cloud Inbound Trunk & Dispatch Rule JSON

Configure your LiveKit Cloud SIP Inbound Trunk and Dispatch Rule using the LiveKit CLI (`lk sip ...`) or LiveKit Cloud Dashboard.

### 3.1 Inbound Trunk (`inbound-trunk.json`)

The `"headers_to_attributes": { "X-": "" }` setting maps any SIP `X-*` header (such as `X-Customer-Tier` and `X-Orig-Caller`) directly onto the LiveKit SIP participant's `attributes` dictionary:

```json
{
  "trunk": {
    "name": "asterisk-gateway-inbound",
    "numbers": [
      "+15550100500"
    ],
    "allowed_addresses": [
      "<YOUR_ASTERISK_PUBLIC_IP>/32"
    ],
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

Route each incoming SIP call into an individual room (e.g., `call-<caller>-<random>`):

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

## 4. Softphone Registration (Zoiper & Linphone)

Register both softphones against your Asterisk host (`<ASTERISK_HOST_IP>:5060`, UDP):

### Zoiper — Extension `1001` (Caller)
- **Domain / Host:** `<ASTERISK_HOST_IP>:5060`
- **Username / Auth Username:** `1001`
- **Password:** `<EXT_1001_PASSWORD>`
- **Transport:** `UDP`
- **Codecs:** `PCMU (ulaw)`, `PCMA (alaw)`, `Opus`

### Linphone — Extension `1002` (Human Escalation Target)
- **SIP Address:** `sip:1002@<ASTERISK_HOST_IP>`
- **SIP Server / Proxy:** `sip:<ASTERISK_HOST_IP>:5060;transport=udp`
- **Password:** `<EXT_1002_PASSWORD>`
- **Codecs:** `PCMU (ulaw)`, `PCMA (alaw)`, `Opus`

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
docker exec -d asterisk-gateway tcpdump -i any -s 0 -w /tmp/sip_call.pcap "udp port 5060"
```

### 5.2 Execute Test Call

1. From **Zoiper (`1001`)**, dial **`500`**.
2. Verify the LiveKit AI agent greets you using your `X-Orig-Caller` (`1001`) and `X-Customer-Tier` (`Enterprise`) attributes.
3. Say: *"I'd like to speak to a human specialist."*
4. Verify **Linphone (`1002`)** rings, answers, and audio bridges cleanly between `1001` and `1002`.

### 5.3 Verify SIP Ladder & Export `.pcap`

In `sngrep`, select the call dialog (`Enter`) and confirm:
1. **Outbound `INVITE`** from Asterisk to `${LIVEKIT_SIP_DOMAIN}` contains:
   - `X-Customer-Tier: Enterprise`
   - `X-Orig-Caller: 1001`
2. **Inbound `SIP REFER`** from LiveKit to Asterisk contains:
   - `Refer-To: <sip:1002@<ASTERISK_PUBLIC_IP>:5060>`
   - Asterisk responds **`202 Accepted`** (no `401 Unauthorized` challenge because `livekit-trunk` omits inbound `auth=`).
3. **Escalation & Teardown**:
   - Asterisk sends **`INVITE 1002`** to Linphone (`from-livekit-transfer` context).
   - Asterisk sends **`NOTIFY`** (`Event: refer`, body `SIP/2.0 200 OK` sipfrag) back to LiveKit.
   - LiveKit sends **`BYE`** to close the AI agent's SIP leg.

Press `F2` in `sngrep` to save the call flow as a `.pcap` file (note: `*.pcap` is excluded in `.gitignore`).
