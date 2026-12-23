"""Text to speech through the Transport (spec §2.1).

Public API: speech, tts_config, wav_wrap.

Qwen only voices an existing assistant reply, so :func:`speech` first runs a
chat turn that repeats the text, then streams ``/api/v2/tts/completions`` for
that reply. Each chunk's ``choices[0].delta.tts`` is base64 PCM16 mono.
"""

from __future__ import annotations

import base64
import binascii
import struct

from . import timing as timings
from .contracts import (
    TTS_SAMPLE_RATE,
    ChatBackend,
    ChatRequest,
    DoneEvent,
    ErrorEvent,
    SpeechRequest,
    SpeechResult,
    Transport,
    tts_path,
)
from .errors import AuthError, EmptyReply, UpstreamRejected
from .payload import tts_payload
from .send_log import SENDS, WEB
from .sse import iter_sse_json, raise_for_chunk

TTS_CONFIG_PATH = "/api/v2/tts/config?omni_speakers=v1&audio_tts_speakers=v1&omni_language=v1&audio_tts_language=v1"
_REPEAT_PROMPT = (
    "Repeat the text between the markers exactly, word for word. "
    "Reply with that text only: no quotes, no markers, no comments.\n"
    "<<<\n{text}\n>>>"
)


def wav_wrap(pcm: bytes, sample_rate: int = TTS_SAMPLE_RATE) -> bytes:
    """Wrap PCM16 mono samples in a 44-byte RIFF/WAVE header."""
    channels, bits = 1, 16
    block_align = channels * bits // 8
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, sample_rate * block_align, block_align, bits,
        b"data", len(pcm),
    )
    return header + pcm


async def tts_config(transport: Transport, token: str | None) -> dict:
    """``GET /api/v2/tts/config`` ``data``: speakers and languages."""
    answer = await transport.fetch_json(TTS_CONFIG_PATH, method="GET", token=token)
    if answer.get("success") is False or not isinstance(answer.get("data"), dict):
        if answer.get("status") == 401:
            raise AuthError("TTS config refused: not authorised", status=401)
        raise UpstreamRejected(f"TTS config refused: {str(answer.get('raw') or answer)[:300]}", status=answer.get("status"))
    return answer["data"]


async def _voice_target(backend: ChatBackend, request: SpeechRequest) -> tuple[str, str]:
    """Run the repeat turn; return (chat id, response id) of the reply to voice."""
    turn = ChatRequest(
        model=request.model,
        messages=[{"role": "user", "content": _REPEAT_PROMPT.format(text=request.text)}],
        reasoning_effort="none",
        token=request.token,
        account=request.account,
        project_id=request.project_id,
        title_text=request.text,
        fallback=False,
    )
    done: DoneEvent | None = None
    async for event in backend.create_chat(turn):
        if isinstance(event, ErrorEvent):
            raise event.error
        if isinstance(event, DoneEvent):
            done = event
    if done is None or not done.parent_id:
        raise EmptyReply("the chat turn for TTS returned no reply id")
    return done.conversation_id, done.parent_id


async def speech(backend: ChatBackend, request: SpeechRequest, *, owner: str = "default") -> SpeechResult:
    """Text to speech: a repeat turn, then the TTS stream of that reply. ``owner``: whose send the latter is
    (``send_log``); it names no model to Qwen."""
    chat_id, response_id = await _voice_target(backend, request)
    send = timings.current().sending = SENDS.send(account=owner, route=WEB, model=None, asked=request.model, kind="voice",
                                                  chat_type="tts", new_chat=False)
    send.begin()
    stream = backend.transport.stream(
        tts_path(chat_id), tts_payload(chat_id, response_id, voice=request.voice), token=request.token,
    )
    audio = bytearray()
    try:
        async for chunk in iter_sse_json(stream):
            raise_for_chunk(chunk)
            for choice in chunk.get("choices") or []:
                if not isinstance(choice, dict) or str(choice.get("index", 0)) != "0":
                    continue
                data = (choice.get("delta") or {}).get("tts")
                if data:
                    try:
                        audio += base64.b64decode(data)
                    except (binascii.Error, ValueError):
                        continue
        if not audio:
            raise EmptyReply("Qwen returned no audio for the TTS request")
        send.end()
    except BaseException as exc:
        send.end(exc, began=bool(audio))
        raise
    finally:
        await _aclose(stream)
    pcm = bytes(audio)
    if request.wav:
        return SpeechResult(wav_wrap(pcm), "wav")
    return SpeechResult(pcm, "pcm16")


async def _aclose(stream: object) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        await close()

