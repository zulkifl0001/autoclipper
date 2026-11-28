"""Async chat stream listeners for Twitch IRC and Kick Pusher WebSockets."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Callable, Awaitable

import websockets

logger = logging.getLogger(__name__)

OnChatCallback = Callable[[str, str, float], Awaitable[None] | None]


async def listen_twitch_chat(
    channel_name: str,
    on_message: OnChatCallback,
    stop_event: asyncio.Event,
) -> None:
    """Connect anonymously to Twitch IRC WebSocket and forward chat messages."""
    clean_channel = channel_name.lstrip("#").lower()
    uri = "wss://irc-ws.chat.twitch.tv:443"
    privmsg_re = re.compile(r"^:(?P<user>[^!]+)![^ ]+ PRIVMSG #[^ ]+ :(?P<msg>.+)$")

    while not stop_event.is_set():
        try:
            async with websockets.connect(uri, ping_interval=30, ping_timeout=10) as ws:
                await ws.send("CAP REQ :twitch.tv/tags")
                await ws.send("NICK justinfan12345")
                await ws.send(f"JOIN #{clean_channel}")
                logger.info("Connected to Twitch chat #%s", clean_channel)

                while not stop_event.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    except asyncio.TimeoutError:
                        continue

                    for line in str(raw).splitlines():
                        if line.startswith("PING"):
                            await ws.send(line.replace("PING", "PONG", 1))
                            continue
                        stripped = line.split(" :", 1)[-1] if line.startswith("@") else line
                        if line.startswith("@"):
                            # Extract user and PRIVMSG body after tags
                            parts = line.split(" ", 1)
                            stripped = parts[1] if len(parts) > 1 else line
                        match = privmsg_re.match(stripped)
                        if match:
                            res = on_message(match.group("user"), match.group("msg"), time.time())
                            if asyncio.iscoroutine(res):
                                await res
        except Exception as exc:
            logger.warning("Twitch chat listener error on #%s: %s; retrying in 5s", clean_channel, exc)
            await asyncio.sleep(5)


async def listen_kick_chat(
    chatroom_id: int | str,
    on_message: OnChatCallback,
    stop_event: asyncio.Event,
) -> None:
    """Connect to Kick Pusher WebSocket chatroom and forward incoming messages."""
    uri = "wss://ws-us2.pusher.com/app/32cbd69e4b950bf97679?protocol=7&client=js&version=8.4.0-rc2&flash=false"
    subscribe_msg = json.dumps(
        {
            "event": "pusher:subscribe",
            "data": {"auth": "", "channel": f"chatrooms.{chatroom_id}.v2"},
        }
    )

    while not stop_event.is_set():
        try:
            async with websockets.connect(uri, ping_interval=30, ping_timeout=10) as ws:
                await ws.send(subscribe_msg)
                logger.info("Connected to Kick chatroom %s", chatroom_id)
                while not stop_event.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    except asyncio.TimeoutError:
                        continue

                    payload = json.loads(raw)
                    if payload.get("event") == "App\\Events\\ChatMessageEvent":
                        data = json.loads(payload.get("data", "{}"))
                        sender = (data.get("sender") or {}).get("username", "anon")
                        content = data.get("content", "")
                        if content:
                            res = on_message(sender, content, time.time())
                            if asyncio.iscoroutine(res):
                                await res
        except Exception as exc:
            logger.warning("Kick chat listener error on room %s: %s; retrying in 5s", chatroom_id, exc)
            await asyncio.sleep(5)
