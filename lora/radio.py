"""Thin MicroPython adapter for micropython-lib lora.AsyncSX1262.

Owns one modem instance and one continuous RX iterator. The official driver
suspends reception during TX and resumes it afterwards. ACK/retry logic stays
in plugin.py, not here.
"""

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio

from .config import validate_pin_config, validate_radio_config


class SX1262Adapter:
    """Hardware adapter with the start/send/receive/stop contract.

    Args:
        pin_dct (dict): SPI bus, SPI pins, CS, BUSY, DIO1, RESET and optional
            RF-switch/TCXO settings.
        config_dct (dict): SX1262 lora_cfg settings validated by config.py.

    Note:
        No hardware is initialized until start() is awaited.
    """

    def __init__(self, pin_dct, config_dct):
        self.pin_dct = validate_pin_config(pin_dct)
        self.config_dct = validate_radio_config(config_dct)

        self._modem = None
        self._receiver = None
        self._tx_lock = asyncio.Lock()
        self._running = False

    async def start(self):
        """Initialize SPI and AsyncSX1262, then arm continuous reception.

        Returns:
            None.
        Raises:
            RuntimeError: Already started.
            OSError: Hardware setup failure.
        """
        if self._running:
            raise RuntimeError("Radio already started")
        # Imports here permit testing the adapter contract on desktop Python.
        from machine import SPI, Pin
        from lora import AsyncSX1262

        p = self.pin_dct
        spi = SPI(p.get("spi_id", 1),
                  baudrate=p.get("spi_baudrate", 2_000_000),
                  polarity=0, phase=0,
                  sck=Pin(p["sck"]), mosi=Pin(p["mosi"]),
                  miso=Pin(p["miso"]))
        try:
            self._modem = AsyncSX1262(
                spi=spi,
                cs=Pin(p["cs"], Pin.OUT, value=1),
                busy=Pin(p["busy"], Pin.IN),
                dio1=Pin(p["dio1"], Pin.IN) if p.get("dio1") is not None else None,
                reset=Pin(p["reset"], Pin.OUT) if p.get("reset") is not None else None,
                dio2_rf_sw=p.get("dio2_rf_sw", True),
                dio3_tcxo_millivolts=p.get("dio3_tcxo_millivolts"),
                dio3_tcxo_start_time_us=p.get("dio3_tcxo_start_time_us", 1000),
                lora_cfg=self.config_dct,
            )
            self._modem.calibrate()
            self._receiver = self._modem.recv_continuous()
            self._running = True
        except Exception:
            self._receiver = None
            self._modem = None
            spi.deinit()
            raise

    async def send(self, packet):
        """Transmit raw bytes; return after local TX completion, not remote ACK.

        Args:
            packet (bytes | bytearray): Encoded packet of at most 255 bytes.
        Returns:
            None.
        Raises:
            RuntimeError: Adapter not started or radio stopped.
            TypeError: Packet is not bytes-like.
            ValueError: Packet length invalid.
        """
        if not self._running:
            raise RuntimeError("Radio not started")
        if not isinstance(packet, (bytes, bytearray)):
            raise TypeError("packet must be bytes or bytearray")
        if not 1 <= len(packet) <= 255:
            raise ValueError("packet must contain 1..255 bytes")
        async with self._tx_lock:
            if not self._running:
                raise RuntimeError("Radio stopped")
            await self._modem.send(packet)

    async def receive(self):
        """Await the next CRC-valid packet from the continuous RX iterator.

        Returns:
            bytes: Received raw packet. Radio metadata is not exposed in V1.
        Raises:
            RuntimeError: Adapter not started or stopped.
        """
        if not self._running:
            raise RuntimeError("Radio not started")
        # Only ONE plugin RX worker may call this method concurrently.
        try:
            packet = await self._receiver.__anext__()
        except StopAsyncIteration:
            raise RuntimeError("Radio receiver stopped")
        return bytes(packet)

    async def stop(self):
        """Stop receiving and put SX1262 into standby; idempotent.

        Returns:
            None.
        """
        if not self._running:
            return
        self._running = False
        if self._modem is not None:
            self._modem.standby()
        self._receiver = None
        self._modem = None
