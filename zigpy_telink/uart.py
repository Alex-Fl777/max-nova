from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import struct
from typing import Callable
from urllib.parse import urlparse

LOGGER = logging.getLogger(__name__)


def crc8_xor(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
    return crc


def pack_frame(msg_type: int, payload: bytes = b"") -> bytes:
    hdr = struct.pack(">HH", msg_type, len(payload))
    crc = crc8_xor(hdr + payload)
    return b"\x55" + hdr + bytes([crc]) + payload + b"\xaa"


@dataclass
class ZbhciFrame:
    msg_type: int
    payload: bytes


class TelinkZbhciProtocol(asyncio.Protocol):
    def __init__(
        self,
        on_frame: Callable[[ZbhciFrame], None],
        on_disconnect: Callable[[Exception | None], None],
    ) -> None:
        self._on_frame = on_frame
        self._on_disconnect = on_disconnect
        self._buf = bytearray()
        self.transport: asyncio.Transport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport

    def connection_lost(self, exc: Exception | None) -> None:
        self.transport = None
        self._on_disconnect(exc)

    def data_received(self, data: bytes) -> None:
        self._buf.extend(data)
        while True:
            idx = self._buf.find(b"\x55")
            if idx < 0:
                self._buf.clear()
                return
            if idx > 0:
                del self._buf[:idx]
            if len(self._buf) < 7:
                return
            msg_type, length = struct.unpack_from(">HH", self._buf, 1)
            total = 7 + length
            if len(self._buf) < total:
                return
            if self._buf[total - 1] != 0xAA:
                del self._buf[:1]
                continue
            crc_got = self._buf[5]
            payload = bytes(self._buf[6 : 6 + length])
            crc_exp = crc8_xor(bytes(self._buf[1:5]) + payload)
            del self._buf[:total]
            if crc_got != crc_exp:
                LOGGER.warning("Bad CRC for msg_type=0x%04X", msg_type)
                continue
            self._on_frame(ZbhciFrame(msg_type=msg_type, payload=payload))

    def send_frame(self, msg_type: int, payload: bytes = b"") -> None:
        if self.transport is None:
            raise ConnectionError("Telink ZBHCI transport is not connected")
        self.transport.write(pack_frame(msg_type, payload))


class TelinkTransport:
    def __init__(self, device_path: str) -> None:
        self._device_path = device_path
        self._protocol: TelinkZbhciProtocol | None = None
        self._cmd_lock = asyncio.Lock()
        self._ack_waiters: dict[int, asyncio.Future[int]] = {}
        self._rsp_waiters: dict[int, asyncio.Future[bytes]] = {}
        self._confirm_waiters: dict[int, asyncio.Future[int]] = {}
        self.on_event: Callable[[ZbhciFrame], None] | None = None
        self.on_connection_lost: Callable[[Exception | None], None] | None = None

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        parsed = urlparse(self._device_path)
        if parsed.scheme != "socket" or not parsed.hostname or not parsed.port:
            raise ValueError(f"Expected socket://host:port, got {self._device_path!r}")

        _, proto = await loop.create_connection(
            lambda: TelinkZbhciProtocol(self._handle_frame, self._handle_disconnect),
            host=parsed.hostname,
            port=parsed.port,
        )
        self._protocol = proto

    def close(self) -> None:
        if self._protocol and self._protocol.transport:
            self._protocol.transport.close()
        self._protocol = None

    def _handle_disconnect(self, exc: Exception | None) -> None:
        self._protocol = None
        err = exc or ConnectionError("Telink ZBHCI TCP connection lost")
        for waiters in (self._ack_waiters, self._rsp_waiters, self._confirm_waiters):
            for fut in waiters.values():
                if not fut.done():
                    fut.set_exception(err)
            waiters.clear()
        if self.on_connection_lost is not None:
            self.on_connection_lost(exc)

    def _handle_frame(self, frame: ZbhciFrame) -> None:
        if frame.msg_type == 0x8000 and len(frame.payload) >= 3:
            orig_type = struct.unpack_from(">H", frame.payload, 0)[0]
            status = frame.payload[2]
            fut = self._ack_waiters.pop(orig_type, None)
            if fut and not fut.done():
                fut.set_result(status)
            return

        if frame.msg_type == 0x8200 and len(frame.payload) >= 9:
            status = frame.payload[7]
            seq = frame.payload[8]
            fut = self._confirm_waiters.pop(seq, None)
            if fut and not fut.done():
                fut.set_result(status)
            return

        fut = self._rsp_waiters.pop(frame.msg_type, None)
        if fut and not fut.done():
            fut.set_result(frame.payload)
            return

        if self.on_event is not None:
            self.on_event(frame)

    async def command(
        self,
        msg_type: int,
        payload: bytes = b"",
        expect_rsp: int | None = None,
        timeout: float = 3.0,
    ) -> tuple[int, bytes | None]:
        async with self._cmd_lock:
            if self._protocol is None:
                raise ConnectionError("Not connected")
            loop = asyncio.get_running_loop()
            ack_fut: asyncio.Future[int] = loop.create_future()
            self._ack_waiters[msg_type] = ack_fut
            rsp_fut: asyncio.Future[bytes] | None = None
            if expect_rsp is not None:
                rsp_fut = loop.create_future()
                self._rsp_waiters[expect_rsp] = rsp_fut

            self._protocol.send_frame(msg_type, payload)
            try:
                status = await asyncio.wait_for(ack_fut, timeout=timeout)
                rsp_payload = (
                    await asyncio.wait_for(rsp_fut, timeout=timeout) if rsp_fut else None
                )
                return status, rsp_payload
            finally:
                self._ack_waiters.pop(msg_type, None)
                if expect_rsp is not None:
                    self._rsp_waiters.pop(expect_rsp, None)

    async def send_aps(self, payload: bytes, wait_confirm: bool = True, timeout: float = 5.0) -> int:
        async with self._cmd_lock:
            if self._protocol is None:
                raise ConnectionError("Not connected")
            loop = asyncio.get_running_loop()
            ack_fut: asyncio.Future[int] = loop.create_future()
            rsp_fut: asyncio.Future[bytes] = loop.create_future()
            self._ack_waiters[0x0901] = ack_fut
            self._rsp_waiters[0x8901] = rsp_fut

            self._protocol.send_frame(0x0901, payload)
            try:
                ack_status = await asyncio.wait_for(ack_fut, timeout=timeout)
                if ack_status != 0:
                    return ack_status
                rsp = await asyncio.wait_for(rsp_fut, timeout=timeout)
                if len(rsp) < 2:
                    return 0xFF
                send_status, seq = rsp[0], rsp[1]
                if send_status != 0 or not wait_confirm:
                    return send_status
                confirm_fut: asyncio.Future[int] = loop.create_future()
                self._confirm_waiters[seq] = confirm_fut
            finally:
                self._ack_waiters.pop(0x0901, None)
                self._rsp_waiters.pop(0x8901, None)

        try:
            return await asyncio.wait_for(confirm_fut, timeout=timeout)
        finally:
            self._confirm_waiters.pop(seq, None)
