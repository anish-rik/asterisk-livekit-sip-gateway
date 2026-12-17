import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from livekit import api, rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    RunContext,
    WorkerOptions,
    cli,
    function_tool,
)
from livekit.plugins import deepgram, google, openai, silero

# Load environment variables from repository root .env if present
load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env")
load_dotenv()

logger = logging.getLogger("sip-gateway-agent")
logger.setLevel(logging.INFO)

TwirpError = getattr(api, "TwirpError", Exception)


def _build_llm():
    """Select an LLM from env, supporting free-tier Groq/Gemini and OpenAI-compatible endpoints."""
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        return openai.LLM(
            model=os.getenv("LLM_MODEL", "llama-3.3-70b-versatile"),
            base_url="https://api.groq.com/openai/v1",
            api_key=groq_key,
        )

    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if gemini_key:
        return google.LLM(
            model=os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"),
            api_key=gemini_key,
        )

    llm_base_url = os.getenv("LLM_BASE_URL", "").strip()
    if llm_base_url:
        return openai.LLM(
            model=os.getenv("LLM_MODEL", "llama3.2"),
            base_url=llm_base_url,
            api_key=os.getenv("LLM_API_KEY", "ollama"),
        )

    return openai.LLM(model=os.getenv("LLM_MODEL", "gpt-4o-mini"))


def _get_sip_attr(attributes: dict[str, str], key: str, default: str) -> str:
    """Read a SIP attribute checking raw X-*, sip.h.*, lk.sip.*, and stripped keys."""
    stripped = key[2:] if key.lower().startswith("x-") else key
    candidates = (
        key,
        key.lower(),
        f"sip.h.{key}",
        f"sip.h.{key.lower()}",
        f"lk.sip.{key}",
        f"sip.{key}",
        stripped,
        stripped.lower(),
    )
    for candidate in candidates:
        value = attributes.get(candidate)
        if value:
            return value
    return default


async def _wait_for_sip_participant(ctx: JobContext) -> rtc.RemoteParticipant:
    """Wait until a SIP participant joins the LiveKit room."""
    for participant in ctx.room.remote_participants.values():
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
            return participant

    loop = asyncio.get_running_loop()
    sip_future: asyncio.Future[rtc.RemoteParticipant] = loop.create_future()

    @ctx.room.on("participant_connected")
    def _on_participant_connected(participant: rtc.RemoteParticipant) -> None:
        if (
            not sip_future.done()
            and participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
        ):
            sip_future.set_result(participant)

    # Re-check in case the SIP participant connected while registering the handler
    for participant in ctx.room.remote_participants.values():
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
            if not sip_future.done():
                sip_future.set_result(participant)
            break

    return await sip_future


class SipGatewayAgent(Agent):
    """Voice AI agent with RFC 3515 SIP REFER cold-transfer escalation."""

    def __init__(
        self,
        ctx: JobContext,
        sip_participant: rtc.RemoteParticipant,
        customer_tier: str,
        orig_caller: str,
    ) -> None:
        self._ctx = ctx
        self._sip_participant = sip_participant
        self._customer_tier = customer_tier
        self._orig_caller = orig_caller

        super().__init__(
            instructions=(
                "You are a concise, helpful voice support assistant connected over SIP. "
                f"The caller's extension/ID is {orig_caller} and their customer tier is {customer_tier}. "
                "Assist the caller with their inquiry. If they ask to speak with a human, "
                "a specialist, or request escalation, call the `transfer_to_human_agent` tool."
            )
        )

    @function_tool()
    async def transfer_to_human_agent(self, context: RunContext) -> str:
        """Transfer the SIP caller to human extension 1002 via RFC 3515 SIP REFER."""
        await context.session.say(
            "Transferring you to a human specialist now, please hold.",
            allow_interruptions=False,
        )

        asterisk_host = os.getenv("ASTERISK_PUBLIC_IP", "").strip()
        if not asterisk_host or asterisk_host == "0.0.0.0":
            logger.error(
                "ASTERISK_PUBLIC_IP is not configured; cannot build SIP REFER target."
            )
            return "Transfer failed: gateway public IP is not configured."

        transfer_target = f"sip:1002@{asterisk_host}:5060"
        lkapi = api.LiveKitAPI()
        try:
            logger.info(
                "Initiating SIP REFER transfer for participant=%s in room=%s to %s",
                self._sip_participant.identity,
                self._ctx.room.name,
                transfer_target,
            )
            await lkapi.sip.transfer_sip_participant(
                api.TransferSIPParticipantRequest(
                    room_name=self._ctx.room.name,
                    participant_identity=self._sip_participant.identity,
                    transfer_to=transfer_target,
                    play_dialtone=True,
                )
            )
            return "SIP transfer initiated successfully."
        except TwirpError as exc:
            logger.exception("LiveKit TwirpError during SIP transfer: %s", exc)
            return "I was unable to complete the transfer right now. Please stay on the line."
        except Exception as exc:
            logger.exception("Unexpected error during SIP transfer: %s", exc)
            return "I encountered an error while transferring your call."
        finally:
            await lkapi.aclose()


async def entrypoint(ctx: JobContext) -> None:
    """LiveKit worker entrypoint for inbound SIP calls."""
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    logger.info("Waiting for SIP participant in room %s...", ctx.room.name)
    sip_participant = await _wait_for_sip_participant(ctx)

    attrs = dict(sip_participant.attributes or {})
    logger.info("SIP participant attributes: %s", attrs)
    customer_tier = _get_sip_attr(attrs, "X-Customer-Tier", "Standard")
    orig_caller = _get_sip_attr(
        attrs, "X-Orig-Caller", attrs.get("sip.phoneNumber", sip_participant.identity)
    )

    logger.info(
        "SIP participant connected: identity=%s, X-Customer-Tier=%s, X-Orig-Caller=%s",
        sip_participant.identity,
        customer_tier,
        orig_caller,
    )

    session = AgentSession(
        stt=deepgram.STT(model="nova-2"),
        llm=_build_llm(),
        tts=deepgram.TTS(),
        vad=silero.VAD.load(),
    )

    agent = SipGatewayAgent(
        ctx=ctx,
        sip_participant=sip_participant,
        customer_tier=customer_tier,
        orig_caller=orig_caller,
    )

    await session.start(room=ctx.room, agent=agent)
    await session.generate_reply(
        instructions=(
            f"Greet the caller warmly. Mention that you see they are calling from "
            f"extension {orig_caller} on the {customer_tier} tier, and ask how you can help."
        )
    )


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))
