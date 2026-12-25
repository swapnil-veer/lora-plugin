"""Versioned JSON wire-protocol contracts; no radio or asyncio dependency.

Every message contains: version, message_id, source, destination, type,
reply_to, payload. Types: DATA, ACK, PING, PONG. Application payload is opaque.
"""

try:
    import ujson as json
except ImportError:
    import json

PROTOCOL_VERSION = 1
MESSAGE_TYPES = ("DATA", "ACK", "PING", "PONG")


def create_message(message_id, source, destination, message_type,
                   payload=None, reply_to=None):
    """Create an unencoded protocol envelope.

    Args:
        message_id (str): Sender-scoped unique ID, e.g. MAIN_01-SESSION-1.
        source (str): Originating node ID.
        destination (str): Intended node ID; unicast only in V1.
        message_type (str): One of DATA, ACK, PING, PONG.
        payload (dict | None): Application fields for DATA, else empty dict.
        reply_to (str | None): Original ID for ACK/PONG or DATA response.

    Returns:
        dict: Complete envelope with all seven mandatory keys.

    Raises:
        ValueError: Invalid field value or message-type relationship.
        TypeError: Incorrect input type.
    """
    if payload is None:
        payload = {}
    message = {
        "version": PROTOCOL_VERSION,
        "message_id": message_id,
        "source": source,
        "destination": destination,
        "type": message_type,
        "reply_to": reply_to,
        "payload": payload,
    }
    validate_message(message)
    return message



def validate_message(message):
    """Validate structure and semantic rules without checking node identity.

    Args:
        message (dict): Decoded message envelope.

    Returns:
        bool: True when valid.

    Raises:
        TypeError: Invalid envelope or field type.
        ValueError: Missing/unknown keys, version/type mismatch, malformed
            IDs, invalid payload, or invalid reply_to for ACK/PONG.

    Rules:
        ACK and PONG require nonempty reply_to and empty payload.
        PING requires empty payload and reply_to=None.
        DATA requires dict payload; reply_to may refer to an application
        request. Source authorization and destination filtering occur in plugin.
    """
    if not isinstance(message, dict):
        raise TypeError("message must be a dict")

    required_keys = {
        "version", "message_id", "source", "destination",
        "type", "reply_to", "payload",
    }
    if set(message) != required_keys:
        raise ValueError("message must contain exactly the seven protocol keys")

    if type(message["version"]) is not int:
        raise TypeError("version must be an integer")
    if message["version"] != PROTOCOL_VERSION:
        raise ValueError("unsupported protocol version")

    for field in ("message_id", "source", "destination"):
        value = message[field]
        if not isinstance(value, str):
            raise TypeError(field + " must be a string")
        if not value.strip():
            raise ValueError(field + " must not be empty")

    # Keep identifiers bounded so malformed packets do not consume resources.
    limits = {"message_id": 64, "source": 16, "destination": 16}
    for field, limit in limits.items():
        value = message[field]
        if len(value) > limit:
            raise ValueError(field + " exceeds maximum length")
        for char in value:
            if not ("A" <= char <= "Z" or "a" <= char <= "z" or
                    "0" <= char <= "9" or char in "_-"):
                raise ValueError(field + " contains invalid characters")

    message_type = message["type"]
    if not isinstance(message_type, str):
        raise TypeError("type must be a string")
    if message_type not in MESSAGE_TYPES:
        raise ValueError("unknown message type")

    reply_to = message["reply_to"]
    if reply_to is not None and not isinstance(reply_to, str):
        raise TypeError("reply_to must be a string or None")
    if isinstance(reply_to, str) and not reply_to.strip():
        raise ValueError("reply_to must not be empty when provided")

    if reply_to is not None:
        if len(reply_to) > 64:
            raise ValueError("reply_to exceeds maximum length")
        for char in reply_to:
            if not ("A" <= char <= "Z" or "a" <= char <= "z" or
                    "0" <= char <= "9" or char in "_-"):
                raise ValueError("reply_to contains invalid characters")

    payload = message["payload"]
    if not isinstance(payload, dict):
        raise TypeError("payload must be a dict")

    if message_type in ("ACK", "PONG"):
        if not reply_to:
            raise ValueError("ACK and PONG require a nonempty reply_to")
        if payload:
            raise ValueError("ACK and PONG payloads must be empty")
    elif message_type == "PING":
        if reply_to is not None:
            raise ValueError("PING reply_to must be None")
        if payload:
            raise ValueError("PING payload must be empty")

    return True

def encode_message(message, max_packet_size=200):
    """Validate and serialize an envelope to compact UTF-8 JSON bytes.

    Args:
        message (dict): Envelope accepted by validate_message().
        max_packet_size (int): Maximum total encoded bytes, including header.

    Returns:
        bytes: JSON-encoded packet ready for radio transmission.

    Raises:
        ValueError: Invalid envelope or packet too large.
        TypeError: Non-JSON-serializable payload.
    """
    validate_message(message)

    if type(max_packet_size) is not int:
        raise TypeError("max_packet_size must be an integer")
    if max_packet_size <= 0:
        raise ValueError("max_packet_size must be greater than zero")

    try:
        serialized = json.dumps(message)
        packet = serialized.encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TypeError("message payload is not JSON-serializable")

    if len(packet) > max_packet_size:
        raise ValueError("Packet too large: " + str(len(packet)) + " bytes")

    return packet


def decode_message(packet, max_packet_size=200):
    """Decode and validate a received packet.

    Args:
        packet (bytes | bytearray): UTF-8 JSON packet from the radio.
        max_packet_size (int): Maximum accepted encoded bytes.

    Returns:
        dict: Validated message envelope.

    Raises:
        TypeError: Packet is not bytes-like.
        ValueError: Oversized, malformed, or semantically invalid packet.
    """
    if not isinstance(packet, (bytes, bytearray)):
        raise TypeError("packet must be bytes or bytearray")
    if type(max_packet_size) is not int:
        raise TypeError("max_packet_size must be an integer")
    if max_packet_size <= 0:
        raise ValueError("max_packet_size must be greater than zero")
    if len(packet) > max_packet_size:
        raise ValueError("Packet too large: " + str(len(packet)) + " bytes")

    try:
        message = json.loads(packet.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        # Covers malformed JSON and invalid UTF-8 on CPython and MicroPython.
        raise ValueError("Malformed JSON or invalid UTF-8 packet")

    if not isinstance(message, dict):
        raise ValueError("Packet must contain a JSON object")

    validate_message(message)
    return message
