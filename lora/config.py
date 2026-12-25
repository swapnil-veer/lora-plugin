"""LoRa plugin and SX1262 radio configuration (MicroPython).

Radio frequency is in kHz, bandwidth is a string in kHz, and power is dBm.
The sample radio settings are for initial bench evaluation only. Check your
module, antenna, and local regulatory limits before transmitting.
"""

DEFAULT_CONFIG = {
    "node_id": None,
    "allowed_sources": [],
    "max_packet_size": 200,
    "ack_timeout_ms": 3000,
    "retry_enabled": False,
    "max_retries": 3,
    "tx_queue_size": 10,
    "rx_queue_size": 10,
    "event_queue_size": 20,
    "control_queue_size": 4,
    "duplicate_cache_size": 64,
}

# Edit to match your actual ESP32 board and SX1262 module.
# All GPIO numbers below are EXAMPLES, not a verified wiring diagram.
pin_dct = {
    "spi_id": 1,
    "sck": 18,
    "mosi": 23,
    "miso": 19,
    "cs": 5,
    "busy": 27,
    "dio1": 26,
    "reset": 14,
    "dio2_rf_sw": True,  # Set only if DIO2 controls the module RF switch.
    "dio3_tcxo_millivolts": None,  # e.g. 1800 only if board needs it.
    "dio3_tcxo_start_time_us": 1000,
    "spi_baudrate": 2_000_000,
}

lora_cfg = {
    "freq_khz": 866000,  # Candidate Indian-band frequency; verify compliance.
    "sf": 7,
    "bw": "125",
    "coding_rate": 5,
    "output_power": 10,
    "rx_boost": True,
}

_ALLOWED_BW = ("7.8", "10.4", "15.6", "20.8", "31.25", "41.7",
               "62.5", "125", "250", "500")


def _check_node_id(value, field):
    """Validate a node identifier consistent with protocol.py V1."""
    if not isinstance(value, str):
        raise TypeError(field + " must be a string")
    if not value or len(value) > 16:
        raise ValueError(field + " must contain 1 to 16 characters")
    for char in value:
        if not ("A" <= char <= "Z" or "a" <= char <= "z" or
                "0" <= char <= "9" or char in "_-"):
            raise ValueError(field + " has an invalid character")


def validate_config(config):
    """Return a validated copy of plugin settings with defaults.

    Args:
        config (dict): User settings; node_id is mandatory.
    Returns:
        dict: Independent normalized settings dictionary.
    Raises:
        TypeError: Incorrect types.
        ValueError: Unknown keys or out-of-range values.
    """
    if not isinstance(config, dict):
        raise TypeError("config must be a dict")
    for key in config:
        if key not in DEFAULT_CONFIG:
            raise ValueError("Unknown plugin config key: " + str(key))
    result = DEFAULT_CONFIG.copy()
    result["allowed_sources"] = []
    result.update(config)
    _check_node_id(result["node_id"], "node_id")
    sources = result["allowed_sources"]
    if not isinstance(sources, (list, tuple)):
        raise TypeError("allowed_sources must be a list or tuple")
    for source in sources:
        _check_node_id(source, "allowed_sources item")
    if len(set(sources)) != len(sources):
        raise ValueError("allowed_sources contains duplicates")
    result["allowed_sources"] = list(sources)
    for key in ("max_packet_size", "ack_timeout_ms", "tx_queue_size",
                "rx_queue_size", "event_queue_size", "control_queue_size",
                "duplicate_cache_size"):
        value = result[key]
        if type(value) is not int:
            raise TypeError(key + " must be an integer")
        if value <= 0:
            raise ValueError(key + " must be positive")
    if result["max_packet_size"] > 255:
        raise ValueError("max_packet_size cannot exceed SX1262 packet limit (255)")
    if type(result["retry_enabled"]) is not bool:
        raise TypeError("retry_enabled must be boolean")
    if type(result["max_retries"]) is not int:
        raise TypeError("max_retries must be integer")
    if result["max_retries"] < 0:
        raise ValueError("max_retries must not be negative")
    return result


def validate_radio_config(config):
    """Validate SX1262 LoRa modem settings without accessing hardware.

    Args:
        config (dict): Driver lora_cfg keys, including freq_khz, sf, bw,
            coding_rate, output_power and rx_boost.
    Returns:
        dict: New validated modem settings dictionary.
    Raises:
        TypeError: Incorrect field type.
        ValueError: Missing/unknown field or invalid range.

    Note:
        These checks do not certify RF legality or module compatibility.
    """
    if not isinstance(config, dict):
        raise TypeError("radio config must be a dict")
    required = ("freq_khz", "sf", "bw", "coding_rate", "output_power")
    optional = ("rx_boost", "syncword", "preamble_len", "invert_iq_rx",
                "invert_iq_tx", "pa_ramp_us")
    for key in config:
        if key not in required and key not in optional:
            raise ValueError("Unknown radio config key: " + str(key))
    for key in required:
        if key not in config:
            raise ValueError("Missing radio config key: " + key)
    result = config.copy()
    for key in ("freq_khz", "sf", "coding_rate", "output_power"):
        if type(result[key]) is not int:
            raise TypeError(key + " must be an integer")
    if not 150000 <= result["freq_khz"] <= 960000:
        raise ValueError("freq_khz outside supported SX1262 range")
    if not 5 <= result["sf"] <= 12:
        raise ValueError("sf must be 5..12")
    if not 4 <= result["coding_rate"] <= 8:
        raise ValueError("coding_rate must be 4..8 (4/4 through 4/8)")
    if not -9 <= result["output_power"] <= 22:
        raise ValueError("output_power must be -9..22 dBm for bare SX1262")
    if not isinstance(result["bw"], str) or result["bw"] not in _ALLOWED_BW:
        raise ValueError("bw must be a supported kHz string, e.g. '125'")
    for key in ("rx_boost", "invert_iq_rx", "invert_iq_tx"):
        if key in result and type(result[key]) is not bool:
            raise TypeError(key + " must be boolean")
    for key in ("syncword", "preamble_len", "pa_ramp_us"):
        if key in result:
            if type(result[key]) is not int:
                raise TypeError(key + " must be integer")
            if result[key] < 0:
                raise ValueError(key + " must not be negative")
    if "preamble_len" in result and result["preamble_len"] == 0:
        raise ValueError("preamble_len must be positive")
    return result


def validate_pin_config(pin_dct):
    """Validate SX1262 GPIO and SPI configuration.

    Args:
        pin_dct (dict): SPI pins, control pins, and radio hardware settings.

    Returns:
        dict: A new validated copy of pin configuration.

    Raises:
        TypeError: Incorrect configuration or field type.
        ValueError: Missing, duplicate, or invalid pin settings.

    Note:
        Does not verify physical GPIO compatibility with the ESP32 board.
    """

    if not isinstance(pin_dct, dict):
        raise TypeError("pin_dct must be a dictionary")

    required_pins = (
        "cs", "busy", "sck", "mosi", "miso"
    )

    optional_pins = (
        "dio1", "reset"
    )

    optional_settings = (
        "spi_id",
        "spi_baudrate",
        "dio2_rf_sw",
        "dio3_tcxo_millivolts",
        "dio3_tcxo_start_time_us",
    )

    allowed_keys = (
        required_pins + optional_pins + optional_settings
    )

    # Reject unknown settings
    for key in pin_dct:
        if key not in allowed_keys:
            raise ValueError("Unknown pin setting: " + str(key))

    # Validate mandatory pins
    for key in required_pins:
        if key not in pin_dct:
            raise ValueError("Missing pin: " + key)

        if type(pin_dct[key]) is not int:
            raise TypeError(key + " must be an integer")

        if pin_dct[key] < 0:
            raise ValueError(key + " must be non-negative")

    # Validate optional GPIO pins
    for key in optional_pins:
        value = pin_dct.get(key)

        if value is not None:
            if type(value) is not int:
                raise TypeError(key + " must be an integer or None")

            if value < 0:
                raise ValueError(key + " must be non-negative")

    # Check duplicate GPIO assignments
    gpio_keys = required_pins + optional_pins

    used_pins = [
        pin_dct[key]
        for key in gpio_keys
        if pin_dct.get(key) is not None
    ]

    if len(used_pins) != len(set(used_pins)):
        raise ValueError("Duplicate GPIO assignments detected")

    # Validate SPI settings
    for key in ("spi_id", "spi_baudrate"):
        if key in pin_dct:
            value = pin_dct[key]

            if type(value) is not int:
                raise TypeError(key + " must be an integer")

            if value < 0:
                raise ValueError(key + " must be non-negative")

    if pin_dct.get("spi_baudrate", 2_000_000) == 0:
        raise ValueError("spi_baudrate must be positive")

    # Validate RF switch configuration
    if "dio2_rf_sw" in pin_dct:
        if type(pin_dct["dio2_rf_sw"]) is not bool:
            raise TypeError("dio2_rf_sw must be boolean")

    # Validate TCXO voltage
    tcxo = pin_dct.get("dio3_tcxo_millivolts")

    if tcxo is not None:
        if type(tcxo) is not int:
            raise TypeError("TCXO voltage must be an integer")

        if not 1600 <= tcxo <= 3300:
            raise ValueError("TCXO voltage must be 1600-3300 mV")

    # Validate TCXO startup time
    if "dio3_tcxo_start_time_us" in pin_dct:
        value = pin_dct["dio3_tcxo_start_time_us"]

        if type(value) is not int:
            raise TypeError("TCXO startup time must be an integer")

        if value < 0:
            raise ValueError("TCXO startup time cannot be negative")

    return pin_dct.copy()