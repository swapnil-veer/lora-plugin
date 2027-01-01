"""Minimal ESP32 + SX1262 LoRa plugin integration example.

Change ROLE to MAIN, VALVE or SENSOR on each ESP32.
GPIO and RF settings are illustrative: verify your actual hardware and region.
"""

import asyncio
from lora import LoRaPlugin, SX1262Adapter, NodeMonitor

ROLE = "MAIN"  # MAIN / VALVE / SENSOR
IDS = {"MAIN": "MAIN_01", "VALVE": "NODE_01", "SENSOR": "NODE_02"}

PINS = {
    "spi_id": 1, "sck": 18, "mosi": 23, "miso": 19,
    "cs": 5, "busy": 27, "dio1": 26, "reset": 14,
    "dio2_rf_sw": True,
}
RADIO = {
    "freq_khz": 866000, "sf": 7, "bw": "125",
    "coding_rate": 5, "output_power": 10, "rx_boost": True,
}


def build_plugin(role, radio=None):
    """Create a plugin with a real radio, or inject a fake in tests."""
    if role not in IDS:
        raise ValueError("Unknown role")
    config = {
        "node_id": IDS[role],
        "allowed_sources": [v for k, v in IDS.items() if k != role],
        "retry_enabled": True,
        "max_retries": 3,
    }
    if radio is None:
        radio = SX1262Adapter(PINS, RADIO)
    return LoRaPlugin(config, radio)


async def read_messages(lora):
    """Receive application DATA; the plugin handles delivery ACKs."""
    while True:
        message = await lora.receive()
        print("Received:", message)
        if ROLE == "VALVE":
            # Example result only; no real valve operation is performed.
            success = await lora.send_data(
                message["source"],
                {"result": "EXAMPLE_ONLY_NOT_EXECUTED"},
                reply_to=message["message_id"],
            )
            print("Result delivery ACK:", success)


async def main():
    lora = build_plugin(ROLE)
    await lora.start()
    asyncio.create_task(read_messages(lora))

    if ROLE == "MAIN":
        monitor = NodeMonitor(lora)
        monitor.register_node("NODE_01", interval_s=60)
        monitor.register_node("NODE_02", interval_s=300)
        await monitor.start()

        success = await lora.send_data("NODE_01", {"action": "ON", "channel": 1})
        print("Command delivery ACK:", success)
        # ACK confirms plugin receipt, NOT physical valve operation.

    elif ROLE == "SENSOR":
        success = await lora.send_data("MAIN_01", {"sample": "PLACEHOLDER"})
        print("Sensor delivery ACK:", success)

    while True:
        await asyncio.sleep(10)


asyncio.run(main())
