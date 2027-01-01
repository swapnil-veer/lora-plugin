"""Desktop integration tests for the existing LoRaPlugin + NodeMonitor.

Run from the project root: python -m pytest -q test_plugin.py
No SX1262 hardware needed. FakeRadio is deliberately kept in this file.
"""

import asyncio
import pytest

from lora import LoRaPlugin, NodeMonitor
from lora.protocol import decode_message


@pytest.fixture(autouse=True)
def micropython_asyncio_compat(monkeypatch):
    """Make MicroPython sleep_ms/wait_for_ms calls work on desktop CPython."""
    if not hasattr(asyncio, "sleep_ms"):
        monkeypatch.setattr(asyncio, "sleep_ms", lambda ms: asyncio.sleep(ms / 1000), raising=False)
    if not hasattr(asyncio, "wait_for_ms"):
        monkeypatch.setattr(
            asyncio, "wait_for_ms",
            lambda awaitable, ms: asyncio.wait_for(awaitable, ms / 1000),
            raising=False,
        )


class FakeRadio:
    """Two connected fake radios. Simulate packet loss without real hardware."""

    def __init__(self):
        self.incoming = asyncio.Queue()
        self.peer = None
        self.sent = []
        self.drop_acks = 0
        self.drop_all = False
        self.running = False

    def connect(self, other):
        self.peer = other
        other.peer = self

    async def start(self):
        self.running = True

    async def send(self, packet):
        if not self.running:
            raise RuntimeError("Fake radio stopped")
        message = decode_message(packet)
        self.sent.append(message)
        if message["type"] == "ACK" and self.drop_acks:
            self.drop_acks -= 1
            return
        if not self.drop_all and self.peer is not None:
            await self.peer.incoming.put(bytes(packet))

    async def receive(self):
        return await self.incoming.get()

    async def stop(self):
        self.running = False


def make_pair(retry=True, retries=1, timeout=40):
    """Build main and sensor/valve plugin using the same real plugin code."""
    a, b = FakeRadio(), FakeRadio()
    a.connect(b)
    main = LoRaPlugin({"node_id": "MAIN_01", "allowed_sources": ["NODE_01"],
                       "ack_timeout_ms": timeout, "retry_enabled": retry,
                       "max_retries": retries}, a)
    node = LoRaPlugin({"node_id": "NODE_01", "allowed_sources": ["MAIN_01"],
                       "ack_timeout_ms": timeout, "retry_enabled": retry,
                       "max_retries": retries}, b)
    return main, node, a, b


async def close_pair(main, node):
    await main.stop()
    await node.stop()


def test_data_ack_true():
    async def scenario():
        main, node, a, b = make_pair()
        await main.start(); await node.start()
        try:
            assert await main.send_data("NODE_01", {"action": "ON"}) is True
            received = await asyncio.wait_for(node.receive(), 1)
            assert received["payload"] == {"action": "ON"}
            assert len([m for m in b.sent if m["type"] == "ACK"]) == 1
        finally:
            await close_pair(main, node)
    asyncio.run(scenario())


def test_lost_ack_retries_same_id_and_succeeds():
    async def scenario():
        main, node, a, b = make_pair(retries=1)
        b.drop_acks = 1
        await main.start(); await node.start()
        try:
            assert await main.send_data("NODE_01", {"value": 42}) is True
            sent_data = [m for m in a.sent if m["type"] == "DATA"]
            assert len(sent_data) == 2
            assert sent_data[0]["message_id"] == sent_data[1]["message_id"]
            assert node.get_status()["duplicates"] == 1
        finally:
            await close_pair(main, node)
    asyncio.run(scenario())


def test_no_ack_returns_false_after_retry_limit():
    async def scenario():
        main, node, a, b = make_pair(retries=1)
        b.drop_all = True  # Node receives DATA but every outgoing ACK is lost.
        await main.start(); await node.start()
        try:
            assert await main.send_data("NODE_01", {"value": 42}) is False
            assert len([m for m in a.sent if m["type"] == "DATA"]) == 2
            assert main.get_status()["unconfirmed"] == 1
        finally:
            await close_pair(main, node)
    asyncio.run(scenario())


def test_duplicate_data_delivered_once_but_acked_twice():
    async def scenario():
        main, node, a, b = make_pair(retries=1)
        b.drop_acks = 1
        await main.start(); await node.start()
        try:
            assert await main.send_data("NODE_01", {"action": "ON"}) is True
            await asyncio.wait_for(node.receive(), 1)
            assert node._rx_queue.empty()
            assert len([m for m in b.sent if m["type"] == "ACK"]) == 2
        finally:
            await close_pair(main, node)
    asyncio.run(scenario())


def test_sensor_data_gets_automatic_ack():
    async def scenario():
        main, sensor, a, b = make_pair()
        await main.start(); await sensor.start()
        try:
            assert await sensor.send_data("MAIN_01", {"moisture": 31}) is True
            data = await asyncio.wait_for(main.receive(), 1)
            assert data["source"] == "NODE_01"
            assert data["payload"]["moisture"] == 31
            assert any(m["type"] == "ACK" for m in a.sent)
        finally:
            await close_pair(main, sensor)
    asyncio.run(scenario())


def test_second_send_waits_for_first_ack():
    async def scenario():
        main, node, a, b = make_pair(retry=False, timeout=100)
        b.drop_acks = 1  # First send must timeout; second can then proceed.
        await main.start(); await node.start()
        try:
            first = asyncio.create_task(main.send_data("NODE_01", {"n": 1}))
            await asyncio.sleep(0.01)
            second = asyncio.create_task(main.send_data("NODE_01", {"n": 2}))
            await asyncio.sleep(0.02)
            assert len([m for m in a.sent if m["type"] == "DATA"]) == 1
            assert await first is False
            assert await second is True
            assert [m["payload"]["n"] for m in a.sent if m["type"] == "DATA"] == [1, 2]
        finally:
            await close_pair(main, node)
    asyncio.run(scenario())


def test_ping_pong_updates_monitor():
    async def scenario():
        main, node, a, b = make_pair()
        await main.start(); await node.start()
        monitor = NodeMonitor(main, {"check_interval_ms": 10, "ping_timeout_ms": 100})
        monitor.register_node("NODE_01", interval_s=1)
        await monitor.start()
        try:
            await asyncio.sleep(0.1)
            assert monitor.get_node_status("NODE_01")["status"] == "ONLINE"
            assert any(m["type"] == "PING" for m in a.sent)
            assert any(m["type"] == "PONG" for m in b.sent)
        finally:
            await monitor.stop()
            await close_pair(main, node)
    asyncio.run(scenario())


def test_offline_after_missed_heartbeats():
    async def scenario():
        main, node, a, b = make_pair()
        await main.start(); await node.start()
        b.drop_all = True  # Node never replies.
        monitor = NodeMonitor(main, {"missed_limit": 2,
                                     "check_interval_ms": 10,
                                     "ping_timeout_ms": 30})
        monitor.register_node("NODE_01", interval_s=1)
        await monitor.start()
        try:
            await asyncio.sleep(1.2)
            assert monitor.get_node_status("NODE_01")["status"] == "OFFLINE"
            assert monitor.get_node_status("NODE_01")["missed_checks"] >= 2
        finally:
            await monitor.stop()
            await close_pair(main, node)
    asyncio.run(scenario())
