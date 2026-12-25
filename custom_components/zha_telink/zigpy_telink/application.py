from __future__ import annotations

import asyncio
import logging
import struct
from typing import Any

import zigpy.application
import zigpy.config
import zigpy.exceptions
import zigpy.state
import zigpy.types as t
import zigpy.zdo.types as zdo_t

from zigpy_telink.uart import TelinkTransport, ZbhciFrame

LOGGER = logging.getLogger(__name__)


class TelinkControllerApplication(zigpy.application.ControllerApplication):
    """zigpy ControllerApplication for Yandex Station Max Telink B91 ZBHCI."""

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self._uart: TelinkTransport | None = None
        self._zdo_lock = asyncio.Lock()

    async def connect(self) -> None:
        path = self.config[zigpy.config.CONF_DEVICE][zigpy.config.CONF_DEVICE_PATH]
        self._uart = TelinkTransport(path)
        self._uart.on_event = self._on_event
        self._uart.on_connection_lost = self._on_connection_lost
        await self._uart.connect()

    async def disconnect(self) -> None:
        if self._uart is not None:
            self._uart.on_connection_lost = None
            self._uart.close()
            self._uart = None

    def _on_connection_lost(self, exc: Exception | None) -> None:
        LOGGER.warning("Telink ZBHCI connection lost: %s", exc)
        self.connection_lost(exc)

    async def watchdog_feed(self) -> None:
        if self._uart is None:
            raise ConnectionError("Not connected")
        status, rsp = await self._uart.command(0x0045, b"", expect_rsp=0x8045, timeout=3.0)
        if status != 0 or rsp is None or len(rsp) != 23:
            raise ConnectionError(f"Watchdog 0x0045 failed: status={status}")

    async def start_network(self) -> None:
        await self.load_network_info()
        coord = self.add_device(ieee=self.state.node_info.ieee, nwk=self.state.node_info.nwk)
        coord.node_desc = zdo_t.NodeDescriptor(
            logical_type=zdo_t.LogicalType.Coordinator,
            complex_descriptor_available=0,
            user_descriptor_available=0,
            reserved=0,
            aps_flags=0,
            frequency_band=zdo_t.NodeDescriptor.FrequencyBand.Freq2400MHz,
            mac_capability_flags=0x0F,
            manufacturer_code=0x115F,
            maximum_buffer_size=127,
            maximum_incoming_transfer_size=100,
            server_mask=11264,
            maximum_outgoing_transfer_size=100,
            descriptor_capability_field=0,
        )
        ep = coord.add_endpoint(1)
        ep.profile_id = 0x0104
        ep.device_type = 0x0400
        await self.register_endpoints()

    async def load_network_info(self, *, load_devices: bool = False) -> None:
        assert self._uart is not None
        status, rsp = await self._uart.command(0x0045, b"", expect_rsp=0x8045)
        if status != 0 or rsp is None or len(rsp) != 23:
            raise zigpy.exceptions.NetworkNotFormed("Failed to query B91 local network info")

        _dev_type, _cap, nwk_formed, pan_id = struct.unpack_from(">BBBH", rsp, 0)
        if nwk_formed == 0 or pan_id == 0xFFFF:
            raise zigpy.exceptions.NetworkNotFormed("B91 network is not formed")

        ext_pan = t.ExtendedPanId(rsp[5:13][::-1])
        short_addr = t.NWK(struct.unpack_from(">H", rsp, 13)[0])
        ieee = t.EUI64(rsp[15:23][::-1])

        self.state.node_info = zigpy.state.NodeInfo(
            nwk=short_addr,
            ieee=ieee,
            logical_type=zdo_t.LogicalType.Coordinator,
        )
        self.state.network_info = zigpy.state.NetworkInfo(
            extended_pan_id=ext_pan,
            pan_id=t.PanId(pan_id),
            nwk_update_id=0,
            nwk_manager_id=short_addr,
            channel=t.uint8_t(15),
            channel_mask=t.Channels.ALL_CHANNELS,
            security_level=5,
            tc_link_key=zigpy.state.Key(
                key=t.KeyData.convert("5a6967426565416c6c69616e63653039"),
                tx_counter=0,
                rx_counter=0,
                seq=0,
                partner_ieee=ieee,
            ),
            network_key=zigpy.state.Key(
                key=t.KeyData([0] * 16),
                tx_counter=0,
                rx_counter=0,
                seq=0,
            ),
            children=[],
        )

    async def write_network_info(
        self, *, network_info: zigpy.state.NetworkInfo, node_info: zigpy.state.NodeInfo
    ) -> None:
        assert self._uart is not None
        channel = int(network_info.channel or 15)
        await self._uart.command(0x0007, bytes([channel]))
        await self._uart.command(0x0001, b"", expect_rsp=0x8906, timeout=5.0)

    async def reset_network_info(self) -> None:
        assert self._uart is not None
        await self._uart.command(0x0005, b"")

    async def permit_ncp(self, time_s: int = 60) -> None:
        assert self._uart is not None
        pl = struct.pack(">HBB", 0xFFFC, max(0, min(254, time_s)), 0x01)
        await self._uart.command(0x0034, pl)

    async def permit_with_link_key(
        self, node: t.EUI64, link_key: t.KeyData, time_s: int = 60
    ) -> None:
        LOGGER.warning("permit_with_link_key not supported on Telink NCP; falling back to permit")
        await self.permit_ncp(time_s)

    async def add_endpoint(self, descriptor: zdo_t.SimpleDescriptor) -> None:
        LOGGER.debug("add_endpoint(ep=%s) handled by B91 firmware", descriptor.endpoint)

    async def force_remove(self, dev: Any) -> None:
        await self.remove_device(dev.ieee, dev.nwk)

    async def send_packet(self, packet: zigpy.types.ZigbeePacket) -> None:
        if self._uart is None:
            raise zigpy.exceptions.DeliveryError("Telink ZBHCI transport is not connected")
        if packet.dst.addr_mode in (t.AddrMode.NWK, t.AddrMode.Broadcast):
            addr_mode_byte = 0x02
            dst_addr = int(packet.dst.address)
            is_group = False
        elif packet.dst.addr_mode == t.AddrMode.Group:
            # Telink ZBHCI groupcast uses addrMode=0x01 and 16-bit group ID (BE).
            addr_mode_byte = 0x01
            dst_addr = int(packet.dst.address)
            is_group = True
        else:
            raise zigpy.exceptions.DeliveryError(
                f"Unsupported addr_mode {packet.dst.addr_mode} in 0x0901"
            )
        dst_nwk = dst_addr

        src_ep = int(packet.src_ep or 0)
        dst_ep = int(packet.dst_ep or 0)
        cluster_id = int(packet.cluster_id)
        profile_id = int(packet.profile_id)
        data = bytes(packet.data.serialize())

        # Native Telink ZBHCI ZDO opcodes serialized with _zdo_lock
        if (
            not is_group
            and profile_id == 0x0000
            and dst_nwk < 0xFFF8
            and len(data) >= 1
            and cluster_id
            in (
                0x0000,
                0x0001,
                0x0002,
                0x0004,
                0x0005,
                0x0021,
                0x0022,
            )
        ):
            async with self._zdo_lock:
                tsn = data[0]
                if cluster_id == 0x0000 and len(data) >= 11:
                    ieee_le = data[1:9]
                    pl = struct.pack(">H", dst_nwk) + ieee_le[::-1] + data[9:11]
                    st, rsp = await self._uart.command(0x0010, pl, expect_rsp=0x8010, timeout=4.0)
                    if st == 0 and rsp and len(rsp) >= 14:
                        nwk_le = struct.pack("<H", struct.unpack_from(">H", rsp, 12)[0])
                        zdo_rsp = bytes([tsn, rsp[3]]) + rsp[4:12][::-1] + nwk_le
                        self._emit_zdo_rsp(dst_nwk, 0x8000, zdo_rsp)
                    return

                if cluster_id == 0x0001 and len(data) >= 5:
                    nwk_interest = struct.unpack_from("<H", data, 1)[0]
                    pl = struct.pack(">HHBB", dst_nwk, nwk_interest, data[3], data[4])
                    st, rsp = await self._uart.command(0x0011, pl, expect_rsp=0x8011, timeout=4.0)
                    if st == 0 and rsp and len(rsp) >= 14:
                        nwk_le = struct.pack("<H", struct.unpack_from(">H", rsp, 12)[0])
                        zdo_rsp = bytes([tsn, rsp[3]]) + rsp[4:12][::-1] + nwk_le
                        self._emit_zdo_rsp(dst_nwk, 0x8001, zdo_rsp)
                    return

                if cluster_id == 0x0002 and len(data) >= 3:
                    nwk_interest = struct.unpack_from("<H", data, 1)[0]
                    st, rsp = await self._uart.command(
                        0x0012, struct.pack(">HH", dst_nwk, nwk_interest), expect_rsp=0x8012, timeout=4.0
                    )
                    if st == 0 and rsp and len(rsp) >= 19:
                        b0, b1, mac_cap, mfr, max_buf, max_in, srv_mask, max_out, desc_cap = (
                            struct.unpack_from(">BBBHBHHHB", rsp, 6)
                        )
                        nd_le = struct.pack(
                            "<BBBHBHHHB",
                            b0,
                            b1,
                            mac_cap,
                            mfr,
                            max_buf,
                            max_in,
                            srv_mask,
                            max_out,
                            desc_cap,
                        )
                        zdo_rsp = bytes([tsn, rsp[3]]) + struct.pack("<H", nwk_interest) + nd_le
                        self._emit_zdo_rsp(dst_nwk, 0x8002, zdo_rsp)
                    return

                if cluster_id == 0x0004 and len(data) >= 4:
                    nwk_interest = struct.unpack_from("<H", data, 1)[0]
                    ep = data[3]
                    st, rsp = await self._uart.command(
                        0x0013, struct.pack(">HHB", dst_nwk, nwk_interest, ep), expect_rsp=0x8013, timeout=4.0
                    )
                    if st == 0 and rsp and len(rsp) >= 8:
                        self._emit_raw_simple_desc_rsp(dst_nwk, tsn, nwk_interest, rsp)
                    return

                if cluster_id == 0x0005 and len(data) >= 3:
                    nwk_interest = struct.unpack_from("<H", data, 1)[0]
                    st, rsp = await self._uart.command(
                        0x0015, struct.pack(">HH", dst_nwk, nwk_interest), expect_rsp=0x8015, timeout=4.0
                    )
                    if st == 0 and rsp and len(rsp) >= 7:
                        zdo_rsp = bytes([tsn, rsp[3]]) + struct.pack("<H", nwk_interest) + rsp[6:]
                        self._emit_zdo_rsp(dst_nwk, 0x8005, zdo_rsp)
                    return

                if cluster_id in (0x0021, 0x0022) and len(data) >= 15:
                    src_ieee_be = data[1:9][::-1]
                    b_src_ep = data[9]
                    b_cluster = struct.unpack_from("<H", data, 10)[0]
                    b_dst_mode = data[12]
                    if b_dst_mode == 0x03 and len(data) >= 22:
                        dst_part = data[13:21][::-1] + data[21:22]
                    elif b_dst_mode == 0x01 and len(data) >= 15:
                        grp = struct.unpack_from("<H", data, 13)[0]
                        dst_part = struct.pack(">H", grp)
                    else:
                        raise zigpy.exceptions.DeliveryError(
                            f"Unsupported bind dst_mode={b_dst_mode}"
                        )
                    pl = src_ieee_be + struct.pack(">BHB", b_src_ep, b_cluster, b_dst_mode) + dst_part
                    hci_cmd = 0x0020 if cluster_id == 0x0021 else 0x0021
                    st, rsp = await self._uart.command(hci_cmd, pl, expect_rsp=0x8020, timeout=4.0)
                    if st == 0 and rsp and len(rsp) >= 4:
                        zdo_rsp = bytes([tsn, rsp[3]])
                        self._emit_zdo_rsp(dst_nwk, cluster_id | 0x8000, zdo_rsp)
                    return

        pl = (
            struct.pack(
                ">BHBBHHH",
                addr_mode_byte,
                dst_addr,
                src_ep,
                dst_ep,
                profile_id,
                cluster_id,
                len(data),
            )
            + data
        )
        wait_confirm = (not is_group) and (dst_addr < 0xFFF8)
        try:
            confirm_status = await self._uart.send_aps(pl, wait_confirm=wait_confirm, timeout=5.0)
        except asyncio.TimeoutError as exc:
            raise zigpy.exceptions.DeliveryError("APS DataConfirm timeout") from exc
        if confirm_status != 0:
            raise zigpy.exceptions.DeliveryError(
                f"APS DataConfirm failed with status=0x{confirm_status:02X}"
            )

    async def group_add(self, nwk: int, ep: int, group_id: int, name: str = "") -> None:
        """Send ZCL Groups (0x0004) AddGroup (0x00) to a device endpoint."""
        name_b = name.encode("utf-8")[:16]
        zcl = bytes([0x01, 0x01, 0x00]) + struct.pack("<HB", group_id & 0xFFFF, len(name_b)) + name_b
        await self._send_zcl_raw(nwk, ep, 0x0004, zcl)

    async def group_remove(self, nwk: int, ep: int, group_id: int) -> None:
        """Send ZCL Groups (0x0004) RemoveGroup (0x03) to a device endpoint."""
        zcl = bytes([0x01, 0x01, 0x03]) + struct.pack("<H", group_id & 0xFFFF)
        await self._send_zcl_raw(nwk, ep, 0x0004, zcl)

    async def scene_store(self, nwk: int, ep: int, group_id: int, scene_id: int) -> None:
        """Send ZCL Scenes (0x0005) StoreScene (0x04) to a device endpoint."""
        zcl = bytes([0x01, 0x01, 0x04]) + struct.pack("<HB", group_id & 0xFFFF, scene_id & 0xFF)
        await self._send_zcl_raw(nwk, ep, 0x0005, zcl)

    async def scene_recall(self, dst: int, ep: int, group_id: int, scene_id: int, is_group: bool = False) -> None:
        """Send ZCL Scenes (0x0005) RecallScene (0x05) via unicast or groupcast."""
        assert self._uart is not None
        zcl = bytes([0x01, 0x01, 0x05]) + struct.pack("<HB", group_id & 0xFFFF, scene_id & 0xFF)
        addr_mode = 0x01 if is_group else 0x02
        pl = struct.pack(">BHBBHHH", addr_mode, dst & 0xFFFF, 1, ep, 0x0104, 0x0005, len(zcl)) + zcl
        await self._uart.send_aps(pl, wait_confirm=not is_group, timeout=5.0)

    async def _send_zcl_raw(self, nwk: int, ep: int, cluster_id: int, zcl: bytes) -> None:
        assert self._uart is not None
        pl = struct.pack(">BHBBHHH", 0x02, nwk & 0xFFFF, 1, ep, 0x0104, cluster_id, len(zcl)) + zcl
        st = await self._uart.send_aps(pl, wait_confirm=True, timeout=5.0)
        if st != 0:
            raise zigpy.exceptions.DeliveryError(f"ZCL cluster 0x{cluster_id:04X} failed: 0x{st:02X}")

    async def remove_device(self, ieee: t.EUI64, nwk: t.NWK) -> None:
        assert self._uart is not None
        # Telink ZBHCI Mgmt_Leave_req (0x0032): dstAddr(2B BE) | ieee(8B BE) | rejoin(1B) | removeChildren(1B)
        pl = struct.pack(">H", int(nwk)) + bytes(ieee)[::-1] + b"\x00\x00"
        await self._uart.command(0x0032, pl)

    def _emit_zdo_rsp(self, src_nwk: int, cluster_id: int, data: bytes) -> None:
        packet = t.ZigbeePacket(
            src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=t.NWK(src_nwk)),
            src_ep=0,
            dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=t.NWK(0x0000)),
            dst_ep=0,
            profile_id=0x0000,
            cluster_id=cluster_id,
            data=t.SerializableBytes(data),
        )
        self.packet_received(packet)

    def _emit_raw_simple_desc_rsp(
        self, src_nwk: int, tsn: int, nwk_interest: int, rsp: bytes
    ) -> None:
        status = rsp[3]
        if status != 0 or len(rsp) < 13:
            self._emit_zdo_rsp(
                src_nwk, 0x8004, bytes([tsn, status]) + struct.pack("<HB", nwk_interest, 0)
            )
            return
        ep = rsp[7]
        prof = struct.unpack_from(">H", rsp, 8)[0]
        dev_id = struct.unpack_from(">H", rsp, 10)[0]
        dev_ver = rsp[12]
        idx = 13
        in_cnt = rsp[idx]
        idx += 1
        in_cls = [struct.unpack_from(">H", rsp, idx + i * 2)[0] for i in range(in_cnt)]
        idx += in_cnt * 2
        out_cnt = rsp[idx]
        idx += 1
        out_cls = [struct.unpack_from(">H", rsp, idx + i * 2)[0] for i in range(out_cnt)]
        desc = (
            struct.pack("<BHHBB", ep, prof, dev_id, dev_ver, in_cnt)
            + b"".join(struct.pack("<H", c) for c in in_cls)
            + bytes([out_cnt])
            + b"".join(struct.pack("<H", c) for c in out_cls)
        )
        zdo_rsp = bytes([tsn, status]) + struct.pack("<HB", nwk_interest, len(desc)) + desc
        self._emit_zdo_rsp(src_nwk, 0x8004, zdo_rsp)

    def _on_event(self, frame: ZbhciFrame) -> None:
        if frame.msg_type == 0x8043 and len(frame.payload) >= 11:
            nwk = t.NWK(struct.unpack_from(">H", frame.payload, 0)[0])
            ieee = t.EUI64(frame.payload[2:10][::-1])
            self.handle_join(nwk=nwk, ieee=ieee, parent_nwk=t.NWK(0x0000))
            return

        if frame.msg_type == 0x8902 and len(frame.payload) >= 16:
            src_nwk = t.NWK(struct.unpack_from(">H", frame.payload, 1)[0])
            dst_nwk = t.NWK(struct.unpack_from(">H", frame.payload, 4)[0])
            src_ep = frame.payload[6]
            dst_ep = frame.payload[7]
            profile_id = frame.payload[8] << 8 | frame.payload[9]
            cluster_id = frame.payload[10] << 8 | frame.payload[11]
            length = struct.unpack_from(">H", frame.payload, 12)[0]
            if len(frame.payload) < 16 + length:
                return
            data = frame.payload[14 : 14 + length]
            lqi = frame.payload[14 + length]
            rssi_raw = frame.payload[15 + length]
            rssi = rssi_raw - 256 if rssi_raw >= 128 else rssi_raw

            packet = t.ZigbeePacket(
                src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=src_nwk),
                src_ep=src_ep,
                dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=dst_nwk),
                dst_ep=dst_ep,
                profile_id=profile_id,
                cluster_id=cluster_id,
                data=t.SerializableBytes(data),
                lqi=lqi,
                rssi=rssi,
            )
            self.packet_received(packet)
