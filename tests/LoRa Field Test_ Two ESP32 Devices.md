# SX1262 two-device PING/PONG field test

Copy **Block A** into `main.py` on the laptop-connected ESP32 and **Block B** into `main.py` on the remote ESP32. Install the same `lora/` package and official `lora-async` + `lora-sx126x` dependencies on both devices. Use the `plugin.py` / `radio.py` versions we designed. **No valve hardware is involved.**

Before transmitting: verify the actual GPIO wiring, SX1262 RF switch/TCXO requirements, antenna connection, legal frequency/power settings, and antenna orientation. Never transmit without an appropriate antenna. The GPIOs below are **examples only**. `LED_PIN=2` is common on some ESP32 boards, but may need changing or may be active-low. Both boards must use identical LoRa settings. The 866 MHz setting is a candidate for India, not a compliance certification.

## Block A: MAIN ESP32, connected to laptop

```python
import asyncio
import time
from machine import Pin
from lora import LoRaPlugin, SX1262Adapter
from lora.protocol import create_message, encode_message

LED_PIN = 2
LED_ON = 1  # Change to 0 for active-low LED
PINS = {
    "spi_id": 1, "spi_baudrate": 2000000,
    "sck": 18, "mosi": 23, "miso": 19,
    "cs": 5, "busy": 27, "dio1": 26, "reset": 14,
    "dio2_rf_sw": True,
}
LORA_CFG = {
    "freq_khz": 866000, "sf": 7, "bw": "125",
    "coding_rate": 5, "output_power": 10, "rx_boost": True,
}

led = Pin(LED_PIN, Pin.OUT, value=1 - LED_ON)
radio = SX1262Adapter(PINS, LORA_CFG)
lora = LoRaPlugin({"node_id": "MAIN_01", "allowed_sources": ["NODE_01"]}, radio)

async def flash():
    led.value(LED_ON)
    await asyncio.sleep_ms(100)
    led.value(1 - LED_ON)

def on_activity(source, kind, message_id, reply_to):
    if source == "NODE_01" and kind == "PONG":
        asyncio.create_task(flash())
        print("PONG from", source, "reply_to", reply_to, "at", time.ticks_ms(), "ms")

async def main():
    await lora.start()
    lora.add_activity_listener(on_activity)
    modem = radio._modem  # Diagnostics only: driver internals, not public API.
    print("MAIN ready: move remote node from 5m to 100m to 1km")
    print("Radio settings:", LORA_CFG)
    print("PING interval: 5 seconds")
    try:
        while True:
            ping_id = lora.send_ping("NODE_01")
            # Estimated RF airtime, NOT end-to-end round-trip time.
            sample = create_message(ping_id, "MAIN_01", "NODE_01", "PING", {})
            nbytes = len(encode_message(sample))
            toa_ms = modem.get_time_on_air_us(nbytes) / 1000
            print("PING", ping_id, "bytes", nbytes,
                  "estimated_TX_airtime_ms", toa_ms,
                  "at", time.ticks_ms(), "ms")
            await asyncio.sleep(5)
    finally:
        lora.remove_activity_listener(on_activity)
        await lora.stop()

asyncio.run(main())
```

## Block B: REMOTE ESP32, battery-powered or USB-powered

```python
import asyncio
import time
from machine import Pin
from lora import LoRaPlugin, SX1262Adapter

LED_PIN = 2
LED_ON = 1  # Change to 0 for active-low LED
PINS = {
    "spi_id": 1, "spi_baudrate": 2000000,
    "sck": 18, "mosi": 23, "miso": 19,
    "cs": 5, "busy": 27, "dio1": 26, "reset": 14,
    "dio2_rf_sw": True,
}
LORA_CFG = {
    "freq_khz": 866000, "sf": 7, "bw": "125",
    "coding_rate": 5, "output_power": 10, "rx_boost": True,
}

led = Pin(LED_PIN, Pin.OUT, value=1 - LED_ON)
radio = SX1262Adapter(PINS, LORA_CFG)
lora = LoRaPlugin({"node_id": "NODE_01", "allowed_sources": ["MAIN_01"]}, radio)

async def flash():
    led.value(LED_ON)
    await asyncio.sleep_ms(100)
    led.value(1 - LED_ON)

def on_activity(source, kind, message_id, reply_to):
    if source == "MAIN_01" and kind == "PING":
        asyncio.create_task(flash())
        print("PING received at", time.ticks_ms(), "ms; PONG queued by plugin")

async def main():
    await lora.start()
    lora.add_activity_listener(on_activity)
    print("REMOTE ready: listening for PING")
    try:
        while True:
            await asyncio.sleep(60)
    finally:
        lora.remove_activity_listener(on_activity)
        await lora.stop()

asyncio.run(main())
```

## Terminal observations

- MAIN prints each PING ID, encoded byte count, **estimated** PING time-on-air, and timestamp. A matching PONG prints its `reply_to` ID and flashes the LED.
- REMOTE LED flashes when PING arrives; plugin automatically queues a PONG.
- This V1 plugin does **not** expose received RSSI/SNR through the activity listener. To measure RSSI/SNR per PONG, we will later add a small metadata-returning API in `radio.py` and pass it to the plugin diagnostics. Do not interpret the displayed airtime as a measured RF value.
- For each distance (5 m, 100 m, 1 km), leave the test running for 2–5 minutes. Record PINGs sent, matching PONGs received, distance, obstacles, antenna height, and power source. Losses may occur because of collision, range, power, or configuration.
- The PING/PONG flow tests radio reachability, **not DATA ACK/retry reliability**. Test DATA/ACK separately afterward.
