"""Original Reaper v1 value encodings, shared by authoring and playback."""
import base64
import re
import struct


_FORMATS = {0: "B", 1: "h", 2: "i", 3: "q", 4: "H", 5: "I", 6: "Q", 7: "f", 8: "d"}


def byte_value(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str):
        raise ValueError("Expected hexadecimal or Base64 bytes")
    text = re.sub(r"[\s-]", "", value)
    if re.fullmatch(r"(?:[0-9a-fA-F]{2})*", text):
        return bytes.fromhex(text)
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, base64.binascii.Error) as error:
        raise ValueError("Expected hexadecimal or Base64 bytes") from error


def encode_value(typ, value, default=None, option=None):
    typ = int(typ)
    if typ in _FORMATS:
        if value is None:
            raise ValueError("A numeric value is required")
        if typ in (7, 8):
            number = float(str(value).replace(",", "."))
        elif isinstance(value, str):
            text = value.strip()
            number = int(text, 16 if text.lower().startswith(("0x", "-0x", "+0x")) else 10)
        else:
            number = int(value)
            if number != value:
                raise ValueError("An integer is required")
        try:
            return struct.pack("<" + _FORMATS[typ], number)
        except (struct.error, OverflowError) as error:
            raise ValueError(f"Value is outside the range of Reaper type {typ}") from error
    if typ == 9:
        if not isinstance(value, str):
            raise ValueError("A string is required")
        return value.encode("ascii", errors="replace")
    if typ in (10, 12):
        if typ == 12 and option and isinstance(value, str) and value in option.get("items", {}):
            value = option["items"][value]
        data = byte_value(value)
        if typ == 12 and option:
            widths = {len(byte_value(item)) for item in option.get("items", {}).values()}
            if len(widths) != 1 or len(data) not in widths:
                raise ValueError("Dictionary entries and selected value must have the same byte width")
        return data
    raise ValueError(f"Reaper type {typ} requires the assembler")


def decode_value(typ, data):
    data = bytes(data)
    if typ in _FORMATS:
        size = struct.calcsize("<" + _FORMATS[typ])
        if len(data) != size:
            raise ValueError("Incomplete numeric read")
        return struct.unpack("<" + _FORMATS[typ], data)[0]
    if typ == 9:
        return data.decode("ascii", errors="replace")
    if typ in (10, 12):
        return data.hex().upper()
    raise ValueError("ASM variables have no scalar value")


def variable_width(variable, option=None, typ=None):
    typ = int(variable["type"] if typ is None else typ)
    if typ in _FORMATS:
        return struct.calcsize("<" + _FORMATS[typ])
    value = variable.get("defaultValue")
    if typ == 12 and option:
        widths = {len(byte_value(item)) for item in option.get("items", {}).values()}
        if len(widths) != 1 or not next(iter(widths)):
            raise ValueError("Dictionary entries must have one nonzero byte width")
        return next(iter(widths))
    return max(1, len(encode_value(typ, value or "")))
