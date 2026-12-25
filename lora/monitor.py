"""Optional heartbeat monitor for the LoRaPlugin main/controller node.

Tracks configured peers, not automatic discovery. Any validated incoming packet
refreshes last_seen; a PONG must match the outstanding PING to complete a probe.
Uses monotonic MicroPython ticks; no valve/sensor application knowledge.
"""

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio
import time


def _ticks_ms():
    """Return monotonic milliseconds (MicroPython, with desktop fallback)."""
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return time.monotonic_ns() // 1000000


def _elapsed(now, then):
    """Return wrap-safe elapsed milliseconds since then."""
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(now, then)
    return now - then


class NodeMonitor:
    """Poll registered nodes and expose UNKNOWN/ONLINE/SUSPECT/OFFLINE status.

    Args:
        lora: LoRaPlugin with send_ping(), add_activity_listener(), and
            remove_activity_listener(). Plugin must be running before start().
        config (dict | None): Optional settings:
            missed_limit (int): Missed probes before OFFLINE, default 3.
            ping_timeout_ms (int): Wait for matching PONG, default 3000.
            check_interval_ms (int): Scheduler wake interval, default 250.

    Rules:
        Registered nodes start UNKNOWN. Any valid received traffic confirms
        connectivity and postpones the next probe. A missed PONG counts as a
        miss only if no valid activity arrived since the probe was sent.
        An ONLINE state means communication was observed, not hardware health.
    """

    def __init__(self, lora, config=None):
        """Validate settings and create an empty registry without starting work."""
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise TypeError("monitor config must be a dict")
        defaults = {"missed_limit": 3, "ping_timeout_ms": 3000,
                    "check_interval_ms": 250}
        for key in config:
            if key not in defaults:
                raise ValueError("unknown monitor setting: " + str(key))
        settings = defaults.copy()
        settings.update(config)
        for key, value in settings.items():
            if type(value) is not int:
                raise TypeError(key + " must be an integer")
            if value <= 0:
                raise ValueError(key + " must be positive")
        self._lora = lora
        self._config = settings
        self._nodes = {}
        self._running = False
        self._task = None

    def register_node(self, node_id, interval_s=60):
        """Register a remote node, initially UNKNOWN.

        Args:
            node_id (str): Unique peer ID, e.g. NODE_01.
            interval_s (int): Idle interval in seconds, e.g. 60 or 300.
        Returns:
            None.
        Raises:
            TypeError: Invalid ID or interval type.
            ValueError: Invalid or duplicate ID, or nonpositive interval.
        """
        if not isinstance(node_id, str):
            raise TypeError("node_id must be a string")
        if not 1 <= len(node_id) <= 16 or not all(
            ("A" <= c <= "Z") or ("a" <= c <= "z") or
            ("0" <= c <= "9") or c in "_-" for c in node_id
        ):
            raise ValueError("invalid node_id")
        if node_id in self._nodes:
            raise ValueError("node already registered")
        if type(interval_s) is not int:
            raise TypeError("interval_s must be integer")
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        # time.ticks_diff is only reliable for intervals below half its period.
        if interval_s > 86400:
            raise ValueError("interval_s must not exceed 86400")
        now = _ticks_ms()
        self._nodes[node_id] = {
            "interval_s": interval_s,
            "status": "UNKNOWN",
            "last_seen_ms": None,
            "missed_checks": 0,
            "pending_ping_id": None,
            "_due_at": now,
            "_ping_sent_at": None,
            "_has_probed": False,
        }

    def unregister_node(self, node_id):
        """Remove a node and its outstanding probe; return True if removed."""
        if node_id not in self._nodes:
            return False
        del self._nodes[node_id]
        return True

    def get_node_status(self, node_id):
        """Return a copy of one node's public status; raise KeyError if absent."""
        node = self._nodes[node_id]
        return {key: node[key] for key in (
            "interval_s", "status", "last_seen_ms", "missed_checks",
            "pending_ping_id")}

    def get_all_nodes(self):
        """Return independent public status snapshots for all registered nodes."""
        return {node_id: self.get_node_status(node_id)
                for node_id in self._nodes}

    async def start(self):
        """Subscribe to validated traffic and start heartbeat scheduling."""
        if self._running:
            raise RuntimeError("NodeMonitor already started")
        self._lora.add_activity_listener(self._on_activity)
        self._running = True
        self._task = asyncio.create_task(self._heartbeat_worker())

    async def stop(self):
        """Stop polling and remove activity listener; safe to call twice."""
        if not self._running:
            return
        self._running = False
        self._lora.remove_activity_listener(self._on_activity)
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    def _on_activity(self, node_id, msg_type, message_id, reply_to):
        """Handle validated plugin callback(source, type, id, reply_to).

        Args:
            node_id (str): Sending node.
            msg_type (str): DATA, ACK, PING, PONG.
            message_id (str): Received message ID.
            reply_to (str | None): ID referenced by ACK/PONG/DATA response.
        Returns:
            None.
        """
        node = self._nodes.get(node_id)
        if node is None:
            return
        now = _ticks_ms()
        node["last_seen_ms"] = now
        node["status"] = "ONLINE"
        node["missed_checks"] = 0
        node["_due_at"] = now
        # A matching PONG completes the probe. Other valid traffic proves the
        # node is alive too, so it can also satisfy the availability check.
        node["pending_ping_id"] = None
        node["_ping_sent_at"] = None

    async def _heartbeat_worker(self):
        """Poll idle nodes sequentially; count missing responses conservatively."""
        while self._running:
            now = _ticks_ms()
            for node_id, node in tuple(self._nodes.items()):
                if not self._running:
                    break
                if node_id not in self._nodes:
                    continue
                interval_ms = node["interval_s"] * 1000
                pending = node["pending_ping_id"]
                if pending is not None:
                    if _elapsed(now, node["_ping_sent_at"]) >= self._config["ping_timeout_ms"]:
                        node["pending_ping_id"] = None
                        node["_ping_sent_at"] = None
                        node["missed_checks"] += 1
                        node["status"] = ("OFFLINE" if node["missed_checks"] >=
                                          self._config["missed_limit"] else "SUSPECT")
                        node["_due_at"] = now
                    continue
                # _due_at represents the last activity or last completed check.
                if node["_has_probed"] and _elapsed(now, node["_due_at"]) < interval_ms:
                    continue
                try:
                    ping_id = self._lora.send_ping(node_id)
                except Exception as exc:
                    # Queue full or plugin stopped: local failure, not evidence
                    # that the remote node is offline. Try again next cycle.
                    print("Heartbeat PING not queued:", node_id, exc)
                    continue
                node["_has_probed"] = True
                node["pending_ping_id"] = ping_id
                node["_ping_sent_at"] = _ticks_ms()
                node["_due_at"] = node["_ping_sent_at"]
                # Only one new probe per scheduler pass to reduce burst traffic.
                break
            if hasattr(asyncio, "sleep_ms"):
                await asyncio.sleep_ms(self._config["check_interval_ms"])
            else:
                await asyncio.sleep(self._config["check_interval_ms"] / 1000)
