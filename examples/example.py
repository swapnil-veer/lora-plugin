"""Integration example for the reusable ESP32/SX1262 MicroPython LoRa plugin.

Copy this file into each device application and adjust DEVICE_ROLE and GPIOs.
The same application-facing API can be used with a fake radio in tests.
Requires completed lora/config.py, radio.py, plugin.py, monitor.py, protocol.py.
"""

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio

from lora import LoRaPlugin, SX1262Adapter, NodeMonitor

# Choose MAIN, VALVE, or SENSOR on each device.
DEVICE_ROLE = "MAIN"
NODE_IDS = {"MAIN": "MAIN_01", "VALVE": "NODE_01", "SENSOR": "NODE_02"}

# EXAMPLE GPIOs only: verify with your actual ESP32 board and SX1262 module.
PIN_CONFIG = {
    "spi_id": 1, "spi_baudrate": 2_000_000,
    "sck": 18, "mosi": 23, "miso": 19,
    "cs": 5, "busy": 27, "dio1": 26, "reset": 14,
    "dio2_rf_sw": True,
    "dio3_tcxo_millivolts": None,
    "dio3_tcxo_start_time_us": 1000,
}

# Bench-test values only. Verify Indian RF compliance and antenna/module limits.
RADIO_CONFIG = {
    "freq_khz": 866000, "sf": 7, "bw": "125",
    "coding_rate": 5, "output_power": 10, "rx_boost": True,
}


def build_plugin(role, radio=None):
    """Build LoRaPlugin using a real adapter or injected test fake.

    Args:
        role (str): MAIN, VALVE, or SENSOR.
        radio (object | None): Optional fake implementing async
            start(), send(bytes), receive(), stop().
    Returns:
        LoRaPlugin: Not yet started.
    """
    if role not in NODE_IDS:
        raise ValueError("Unknown role")
    node_id = NODE_IDS[role]
    peers = [value for value in NODE_IDS.values() if value != node_id]
    settings = {
        "node_id": node_id,
        "allowed_sources": peers,
        "ack_timeout_ms": 3000,
        "retry_enabled": True,
        "max_retries": 3,
    }
    if radio is None:
        radio = SX1262Adapter(PIN_CONFIG, RADIO_CONFIG)
    return LoRaPlugin(settings, radio)


async def receive_application_data(lora):
    """Consume application DATA; protocol ACKs are handled by LoRaPlugin."""
    while True:
        message = await lora.receive()
        print("DATA from", message["source"], message["payload"])
        # Do not perform valve operations here in the example.
        # Your real application may dispatch to a separate valve/sensor service.
        if DEVICE_ROLE == "VALVE":
            # Demonstrate an application result, NOT a claim of valve operation.
            confirmed = await lora.send_data(
                message["source"],
                {"result": "EXAMPLE_ONLY_NOT_EXECUTED"},
                reply_to=message["message_id"],
            )
            print("Result DATA delivery acknowledged:", confirmed)


async def main():
    """Start communication, optionally monitor peers, and shut down safely."""
    lora = build_plugin(DEVICE_ROLE)
    monitor = None
    consumer = None
    try:
        await lora.start()
        consumer = asyncio.create_task(receive_application_data(lora))

        if DEVICE_ROLE == "MAIN":
            monitor = NodeMonitor(lora, {"missed_limit": 3,
                                         "ping_timeout_ms": 3000})
            monitor.register_node("NODE_01", interval_s=60)
            monitor.register_node("NODE_02", interval_s=300)
            await monitor.start()

            # This waits cooperatively for ACK or retry exhaustion.
            acknowledged = await lora.send_data(
                "NODE_01", {"action": "ON", "channel": 1}
            )
            print("Delivery acknowledged:", acknowledged)
            # ACK does NOT mean the valve physically operated.
            # Wait for a separate application DATA result in your real system.

        elif DEVICE_ROLE == "SENSOR":
            # Demonstration only: replace with a real sensor reading.
            acknowledged = await lora.send_data(
                "MAIN_01", {"sample": "PLACEHOLDER"}
            )
            print("Sensor DATA delivery acknowledged:", acknowledged)

        while True:
            if monitor is not None:
                print("Node connectivity:", monitor.get_all_nodes())
            await asyncio.sleep(10)
    finally:
        if monitor is not None:
            await monitor.stop()
        if consumer is not None:
            consumer.cancel()
            try:
                await consumer
            except asyncio.CancelledError:
                pass
        await lora.stop()


if __name__ == "__main__":
    asyncio.run(main())
