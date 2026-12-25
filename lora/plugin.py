"""Reliable LoRa P2P messaging for MicroPython.

V1 uses Stop-and-Wait for DATA. The caller awaits send_data() and gets
True for an authenticated-by-allowlist, matching ACK, or False if delivery
remains unconfirmed. ACK is NOT application execution confirmation.

Requires sibling protocol.py, config.py, radio.py. No radio driver imports here.
"""

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio
import time
import os

from .config import validate_config
from .protocol import create_message, encode_message, decode_message


class QueueFullError(Exception):
    """A bounded message queue has no available capacity."""


class LoRaPlugin:
    """Application-independent DATA/ACK/PING/PONG messaging layer.

    Args:
        config (dict): Plugin config with node_id and allowed_sources.
        radio: Started via start(); async start/send/receive/stop methods.

    Notes:
        Only one outgoing DATA waits for an ACK at a time. The RX worker
        keeps listening and ACKs incoming DATA independently. No persistence,
        encryption, or cryptographic sender authentication in this prototype.
    """

    def __init__(self, config, radio):
        """Validate configuration and allocate queues; do not start radio."""
        self.config = validate_config(config)
        self.node_id = self.config["node_id"]
        self.radio = radio
        self._rx_queue = asyncio.Queue(self.config["rx_queue_size"])
        self._control_queue = asyncio.Queue(self.config["control_queue_size"])
        self._data_lock = asyncio.Lock()
        self._ack_event = asyncio.Event()
        self._pending_id = None
        self._pending_source = None
        self._running = False
        self._rx_task = None
        self._control_task = None
        self._listeners = []
        self._recent = []
        self._sequence = 0
        self._session = None
        self._stats = {"received": 0, "invalid": 0, "duplicates": 0,
                       "acknowledged": 0, "unconfirmed": 0}

    def _next_message_id(self):
        """Return a sender/session/sequence identifier unique within a boot."""
        self._sequence += 1
        return "%s-%s-%d" % (self.node_id, self._session, self._sequence)

    async def start(self):
        """Initialize radio and start independent RX/control TX workers."""
        if self._running:
            raise RuntimeError("Plugin already running")
        # os.urandom availability/entropy must be checked on target firmware.
        self._session = os.urandom(8).hex()
        self._sequence = 0
        await self.radio.start()
        self._running = True
        self._rx_task = asyncio.create_task(self._rx_worker())
        self._control_task = asyncio.create_task(self._control_tx_worker())

    async def stop(self):
        """Stop workers and radio; cancel any outstanding send_data call.

        Call only after application send tasks have been cancelled/joined.
        """
        if not self._running:
            return
        self._running = False
        self._ack_event.set()
        for task in (self._rx_task, self._control_task):
            if task is not None:
                task.cancel()
        await asyncio.sleep_ms(0)
        await self.radio.stop()
        self._pending_id = None
        self._pending_source = None

    async def send_data(self, destination, payload, reply_to=None):
        """Send DATA and await its delivery ACK, with optional retries.

        Args:
            destination (str): Destination node identifier.
            payload (dict): Opaque application payload.
            reply_to (str | None): Original application request ID if replying.
        Returns:
            bool: True on matching ACK, False if delivery is unconfirmed.
        Raises:
            RuntimeError: Plugin stopped or local radio failure.
            ValueError/TypeError: Invalid message or oversized packet.

        Retries preserve the same message ID. A False result does NOT mean
        the destination definitely failed to receive the DATA.
        """
        if not self._running:
            raise RuntimeError("Plugin not running")
        async with self._data_lock:
            if not self._running:
                raise RuntimeError("Plugin stopped")
            msg = create_message(self._next_message_id(), self.node_id,
                                 destination, "DATA", payload, reply_to)
            packet = encode_message(msg, self.config["max_packet_size"])
            self._pending_id = msg["message_id"]
            self._pending_source = destination
            self._ack_event.clear()
            retries = self.config["max_retries"] if self.config["retry_enabled"] else 0
            try:
                for attempt in range(retries + 1):
                    if not self._running:
                        raise RuntimeError("Plugin stopped")
                    # Control ACK/PONG may transmit concurrently; radio adapter
                    # serializes the actual SX1262 send operations.
                    await self.radio.send(packet)
                    if self._ack_event.is_set():
                        self._stats["acknowledged"] += 1
                        return True
                    try:
                        await asyncio.wait_for_ms(
                            self._ack_event.wait(), self.config["ack_timeout_ms"])
                        if not self._running:
                            raise RuntimeError("Plugin stopped")
                        self._stats["acknowledged"] += 1
                        return True
                    except asyncio.TimeoutError:
                        if attempt < retries:
                            # Simple bounded jitter/backoff, no wall-clock dependency.
                            delay = min(1000 * (5 ** attempt) // (4 ** attempt), 8000)
                            jitter = int.from_bytes(os.urandom(2), "little") % 501
                            await asyncio.sleep_ms(delay + jitter)
                            if self._ack_event.is_set():
                                self._stats["acknowledged"] += 1
                                return True
                self._stats["unconfirmed"] += 1
                return False
            finally:
                self._pending_id = None
                self._pending_source = None
                self._ack_event.clear()

    async def receive(self):
        """Return the next accepted DATA envelope, waiting cooperatively."""
        return await self._rx_queue.get()

    def send_ping(self, destination):
        """Queue a heartbeat PING without awaiting a PONG; return PING ID.

        Intended for NodeMonitor. It must correlate incoming PONG reply_to.
        Raises QueueFullError when control capacity is exhausted.
        """
        if not self._running:
            raise RuntimeError("Plugin stopped")
        msg = create_message(self._next_message_id(), self.node_id,
                             destination, "PING", {})
        self._enqueue_control(msg)
        return msg["message_id"]

    def add_activity_listener(self, callback):
        """Register callback(source, type, message_id, reply_to).

        Callback must be synchronous and fast. No application logic or I/O.
        """
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_activity_listener(self, callback):
        """Unregister a previously added activity callback."""
        if callback in self._listeners:
            self._listeners.remove(callback)

    def get_status(self):
        """Return a snapshot of running state and packet statistics."""
        result = dict(self._stats)
        result.update({"running": self._running, "node_id": self.node_id,
                       "pending_ack": self._pending_id,
                       "rx_queue_size": self._rx_queue.qsize(),
                       "control_queue_size": self._control_queue.qsize()})
        return result

    def _enqueue_control(self, message):
        """Enqueue an ACK/PONG/PING; fail visibly if the queue is full."""
        packet = encode_message(message, self.config["max_packet_size"])
        try:
            self._control_queue.put_nowait(packet)
        except asyncio.QueueFull:
            raise QueueFullError("Control TX queue full")

    async def _control_tx_worker(self):
        """Transmit ACK/PONG/PING while DATA send_data awaits an ACK."""
        while self._running:
            packet = await self._control_queue.get()
            try:
                await self.radio.send(packet)
            except Exception as exc:
                # Do not terminate control processing on one radio error.
                print("LoRa control TX error:", exc)

    def _notify_activity(self, msg):
        """Notify heartbeat observers after source/destination checks."""
        for callback in self._listeners:
            try:
                callback(msg["source"], msg["type"],
                         msg["message_id"], msg["reply_to"])
            except Exception as exc:
                print("LoRa activity callback error:", exc)

    async def _rx_worker(self):
        """Receive, decode, filter, and dispatch packets continuously."""
        while self._running:
            try:
                raw = await self.radio.receive()
                msg = decode_message(raw, self.config["max_packet_size"])
            except (ValueError, TypeError):
                self._stats["invalid"] += 1
                continue
            except Exception as exc:
                if self._running:
                    print("LoRa RX error:", exc)
                    await asyncio.sleep_ms(100)
                continue
            if msg["destination"] != self.node_id:
                continue
            if msg["source"] not in self.config["allowed_sources"]:
                self._stats["invalid"] += 1
                continue
            self._stats["received"] += 1
            self._notify_activity(msg)
            kind = msg["type"]
            if kind == "ACK":
                if (msg["reply_to"] == self._pending_id and
                        msg["source"] == self._pending_source):
                    self._ack_event.set()
            elif kind == "PING":
                pong = create_message(self._next_message_id(), self.node_id,
                                      msg["source"], "PONG", {}, msg["message_id"])
                try:
                    self._enqueue_control(pong)
                except QueueFullError:
                    print("LoRa PONG dropped: control queue full")
            elif kind == "DATA":
                identity = (msg["source"], msg["message_id"])
                if identity in self._recent:
                    self._stats["duplicates"] += 1
                else:
                    try:
                        self._rx_queue.put_nowait(msg)
                    except asyncio.QueueFull:
                        # No ACK: message was not accepted by the application queue.
                        print("LoRa DATA not accepted: RX queue full")
                        continue
                    self._recent.append(identity)
                    if len(self._recent) > self.config["duplicate_cache_size"]:
                        self._recent.pop(0)
                ack = create_message(self._next_message_id(), self.node_id,
                                     msg["source"], "ACK", {}, msg["message_id"])
                try:
                    self._enqueue_control(ack)
                except QueueFullError:
                    print("LoRa ACK dropped: control queue full")
            # PONG requires no ACK; activity listeners receive reply_to.
