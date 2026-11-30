"""Original Reaper v1 trainer export, independent of the live patch engine.

Wire contract: Reaper 1.0.4.2 / MultiTrainer 1.1.8.2; cross-checked with
Phoenix's legacy ShnExtCodec. No Phoenix schema extensions are emitted.
"""
import base64
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import zlib
from uuid import UUID

import aes_cbc


class ExportError(ValueError):
    pass


_STREAM = bytes.fromhex(
    "041402800120F3EB030102800020F3EB051802800020F3EB001C0280710F8CBF"
    "F20E060803061010000724C808050E3E000420C8010725C8000528C800062CC8")
_PROCESS_KEY = hashlib.sha256(b"#my*S3cr3t").digest()
_NRBF = bytes.fromhex("0001000000FFFFFFFF01000000000000000601000000")
_ROOT_KEYS = "Modder patchEntries dictionarys label Comment ProcessName Game Cusa Version Cover".split()
_PATCH_KEYS = "info name index author isMasterCode isIgnored Variables".split()
_VAR_KEYS = ("index defaultValue newValue type editor isAlwaysEnabled isStatic offsetFinder "
             "offsetFinderPtr option label DisplayName comment baseId offset").split()
_FINDER_KEYS = "sectionId UniqueAOB Mask ptr".split()
_MAX_EXPANDED = 256 * 1024 * 1024
_U64 = (1 << 64) - 1


def _keys(value, allowed, context):
    if not isinstance(value, dict):
        raise ExportError(f"{context}: expected an object")
    extra = set(value) - set(allowed)
    if extra:
        raise ExportError(f"{context}: not supported by Reaper v1: {', '.join(sorted(extra))}")


def _integer(value, context, minimum=0, maximum=_U64):
    try:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError()
        result = int(value, 0) if isinstance(value, str) else value
        if not minimum <= result <= maximum:
            raise ValueError()
        return result
    except ValueError:
        raise ExportError(f"{context}: expected an integer in {minimum}..{maximum}") from None


def _text(value, context, nullable=True):
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise ExportError(f"{context}: expected text")
    return value


def _boolean(value, context):
    if not isinstance(value, bool):
        raise ExportError(f"{context}: expected true or false")
    return value


def _json(value):
    # The original .NET Framework writer uses Double.ToString("R"): G15,
    # falling back to G17 when needed to round-trip, and upper-case exponents.
    def emit(item):
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ExportError("Non-finite numbers are not supported")
            text = format(item, ".15g") if item else "0"
            if float(text) != item:
                text = format(item, ".17g")
            text = text.replace("e", "E")
            return text if "." in text or "E" in text else text + ".0"
        if isinstance(item, dict):
            return "{" + ",".join(json.dumps(k, ensure_ascii=True) + ":" + emit(v) for k, v in item.items()) + "}"
        if isinstance(item, list):
            return "[" + ",".join(emit(v) for v in item) + "]"
        return json.dumps(item, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    try:
        return emit(value).encode("ascii")
    except (ValueError, TypeError) as error:
        raise ExportError(f"Invalid trainer value: {error}") from error


def _deflate(data):
    compressor = zlib.compressobj(level=6, wbits=-15)
    return compressor.compress(data) + compressor.flush()


def _inflate(data):
    inflater = zlib.decompressobj(-15)
    try:
        result = inflater.decompress(data, _MAX_EXPANDED + 1)
        if len(result) > _MAX_EXPANDED or not inflater.eof or inflater.unused_data:
            raise ExportError("Invalid or oversized legacy Deflate payload")
        return result
    except zlib.error as error:
        raise ExportError("Invalid legacy Deflate payload") from error


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _unb64(text):
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, TypeError) as error:
        raise ExportError("Invalid legacy Base64 value") from error


def _crypt(data, key, iv, encrypt=True):
    if encrypt:
        return aes_cbc.cbc_encrypt(key, iv, aes_cbc.pkcs7_pad(data))
    try:
        if not data or len(data) % 16:
            raise ValueError("invalid ciphertext length")
        return aes_cbc.pkcs7_unpad(aes_cbc.cbc_decrypt(key, iv, data))
    except ValueError as error:
        raise ExportError("Invalid legacy ciphertext") from error


def _process_bytes(name):
    data = name.encode("utf-8")
    size, prefix = len(data), bytearray(_NRBF)
    while size >= 128:
        prefix.append((size & 127) | 128)
        size >>= 7
    return bytes(prefix) + bytes([size]) + data + b"\x0b"


def encrypt_process_name(name, iv=None):
    if name is None:
        return None
    iv = os.urandom(16) if iv is None else iv
    if len(iv) != 16:
        raise ExportError("Process-name IV must contain 16 bytes")
    return _b64(iv + _crypt(_process_bytes(name), _PROCESS_KEY, iv))


def decrypt_process_name(token):
    if token is None:
        return None
    payload = _unb64(token)
    if len(payload) < 32:
        raise ExportError("Invalid encrypted process name")
    data = _crypt(payload[16:], _PROCESS_KEY, payload[:16], False)
    if not data.startswith(_NRBF):
        raise ExportError("Invalid legacy process-name string record")
    pos, size, shift = len(_NRBF), 0, 0
    while pos < len(data) and shift < 35:
        value = data[pos]
        pos += 1
        size |= (value & 127) << shift
        if value < 128:
            break
        shift += 7
    if pos + size + 1 != len(data) or data[-1] != 11:
        raise ExportError("Invalid legacy process-name length")
    return data[pos:pos + size].decode("utf-8")


def _patch_crypt(data, position, encrypt=True):
    # Legacy implementation repeats one byte; it does not consume a 32-byte slice.
    key = bytes([_STREAM[(position * 5) % 64]]) * 32
    iv = bytes([_STREAM[(position * 5) % 32]]) * 16
    return _crypt(data, key, iv, encrypt)


def encode(profile, process_iv=None):
    """Encode a plain v1 profile. process_iv is a test seam; production uses randomness."""
    validate_profile(profile)
    envelope = copy.deepcopy(profile)
    envelope["patchEntries"] = [_b64(_patch_crypt(_deflate(_json(patch)), i))
                                for i, patch in enumerate(profile["patchEntries"])]
    envelope["ProcessName"] = encrypt_process_name(profile["ProcessName"], process_iv)
    return _deflate(_json(envelope))


def decode(data):
    """Read a v1 export for staged-file verification, never arbitrary .NET objects."""
    if len(data) > 64 * 1024 * 1024:
        raise ExportError("Legacy trainer exceeds the file-size limit")
    try:
        profile = json.loads(_inflate(data).decode("ascii"))
        _keys(profile, _ROOT_KEYS, "Trainer")
        entries = profile["patchEntries"]
        if not isinstance(entries, list) or len(entries) > 10000:
            raise ExportError("Invalid legacy patch list")
        profile["patchEntries"] = [json.loads(_inflate(_patch_crypt(_unb64(token), i, False)).decode("ascii"))
                                   for i, token in enumerate(entries)]
        profile["ProcessName"] = decrypt_process_name(profile["ProcessName"])
        # Older original writers omitted optional metadata when it was null.
        for key in ("label", "Comment", "Cover"):
            profile.setdefault(key, None)
        for patch in profile["patchEntries"]:
            if isinstance(patch, dict):
                for key, default in (("info", None), ("index", 0), ("author", None),
                                     ("isMasterCode", False), ("isIgnored", False)):
                    patch.setdefault(key, default)
                entries = patch.get("Variables")
                if isinstance(entries, list):
                    for value in entries:
                        if isinstance(value, dict) and "Prop90" in value:
                            # The original writer can include this transient runtime flag.
                            _boolean(value.pop("Prop90"), "Variable.Prop90")
        validate_profile(profile, check_references=False)
        return profile
    except (KeyError, UnicodeError, json.JSONDecodeError) as error:
        raise ExportError(f"Malformed legacy trainer: {error}") from error


def _dictionary(value, context):
    _keys(value, ("Label", "items"), context)
    label = _text(value.get("Label"), context + ".Label", False)
    items = value.get("items")
    if not label or not isinstance(items, dict):
        raise ExportError(f"{context}: dictionary needs a label and items")
    for key, item in items.items():
        _text(key, context + " key", False)
        _text(item, context + " value", False)
    return {"Label": label, "items": dict(items)}


def _variable(value, context):
    _keys(value, _VAR_KEYS, context)
    defaults = dict(index=0, defaultValue=0, newValue=None, type=6, editor=None,
                    isAlwaysEnabled=False, isStatic=False, offsetFinder=None,
                    offsetFinderPtr=None, option=None, label="", DisplayName=None,
                    comment=None, baseId="", offset=0)
    result = {key: copy.deepcopy(value.get(key, default)) for key, default in defaults.items()}
    result["index"] = _integer(result["index"], context + ".index", -2147483648, 2147483647)
    result["type"] = typ = _integer(result["type"], context + ".type", 0, 12)
    result["offset"] = _integer(result["offset"], context + ".offset")
    for key in ("label", "DisplayName", "comment", "baseId"):
        _text(result[key], context + "." + key, key in ("DisplayName", "comment"))
    if not result["label"]:
        raise ExportError(f"{context}: variable label is empty")
    for key in ("isAlwaysEnabled", "isStatic"):
        _boolean(result[key], context + "." + key)
    editor = result["editor"]
    if editor is not None:
        _keys(editor, ("editType", "varType"), context + ".editor")
        result["editor"] = {"editType": _integer(editor.get("editType", 0), context + ".editType", 0, 2),
                            "varType": _integer(editor.get("varType", 0), context + ".varType", 0, 12)}
    finder = result["offsetFinder"]
    if finder is not None:
        _keys(finder, _FINDER_KEYS, context + ".offsetFinder")
        pat = _unb64(finder.get("UniqueAOB"))
        mask = None if finder.get("Mask") is None else _unb64(finder["Mask"])
        if not pat or (mask is not None and (len(pat) != len(mask) or not any(mask) or any(k not in (0, 1) for k in mask))):
            raise ExportError(f"{context}: AOB pattern and 0/1 mask must have equal, nonzero lengths")
        result["offsetFinder"] = dict(sectionId=_integer(finder.get("sectionId", 0), context + ".sectionId", -2147483648, 2147483647),
                                      UniqueAOB=finder["UniqueAOB"], Mask=finder.get("Mask"),
                                      ptr=_integer(finder.get("ptr", 0), context + ".ptr", -2147483648, 2147483647))
    if result["offsetFinderPtr"] is not None:
        raise ExportError(f"{context}: original v1 cannot persist a usable offsetFinderPtr chain")
    if result["option"] is not None:
        result["option"] = _dictionary(result["option"], context + ".option")
    for key in ("defaultValue", "newValue"):
        item = result[key]
        if item is None:
            continue
        if typ in (9, 10, 11, 12):
            # Native Newtonsoft object values include both hex text and serialized
            # byte[] Base64. Preserve the representation; loading is not activation.
            _text(item, context + "." + key, False)
        elif isinstance(item, (dict, list)) or not isinstance(item, (int, float, str, bool)):
            raise ExportError(f"{context}.{key}: expected a numeric value")
        elif isinstance(item, float) and not math.isfinite(item):
            raise ExportError(f"{context}.{key}: non-finite numbers are not supported")
        elif typ in (1, 2, 3, 4, 5, 6):
            bits = {1: 16, 2: 32, 3: 64, 4: 16, 5: 32, 6: 64}[typ]
            minimum = -(1 << (bits - 1)) if typ <= 3 else 0
            maximum = (1 << (bits - (typ <= 3))) - 1
            if isinstance(item, str):
                if not re.fullmatch(r"[+-]?\d+", item.strip()):
                    raise ExportError(f"{context}.{key}: expected a decimal integer")
                item = int(item, 10)
            _integer(item, context + "." + key, minimum, maximum)
        elif typ in (7, 8):
            try:
                number = float(item)
                if not math.isfinite(number) or (typ == 7 and abs(number) > 3.4028234663852886e38):
                    raise ValueError()
            except (ValueError, OverflowError):
                raise ExportError(f"{context}.{key}: value is outside the floating-point range") from None
    return result


def _entry(label, default, new=None, typ=11, static=False, base="", offset=0):
    return dict(index=0, defaultValue=default, newValue=new, type=typ, editor=None,
                isAlwaysEnabled=False, isStatic=static, offsetFinder=None, offsetFinderPtr=None,
                option=None, label=label, DisplayName=None, comment=None, baseId=base, offset=offset)


_NUMBER = re.compile(r"(?<![\w.])(?:0[xX][0-9a-fA-F]+|\d+)(?![\w.])")
_QUOTED = re.compile(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''')


def _explicit_numbers(line, radix=10):
    parts = _QUOTED.split(line)
    for i in range(0, len(parts), 2):
        parts[i] = _NUMBER.sub(lambda m: m[0] if m[0].lower().startswith("0x") else hex(int(m[0], radix)), parts[i])
    return "".join(parts)


def _source_variables(doc):
    return next((doc[k] for k in ("Variables", "variables", "cheats", "Cheats", "items", "codes", "Codes") if doc.get(k)), [])


def _check_source_relocation(source, address, data):
    import asm_tools
    from capstone import CS_GRP_BRANCH_RELATIVE
    from capstone.x86_const import X86_OP_MEM, X86_REG_RIP, X86_REG_EIP
    try:
        relocated = asm_tools.assemble(source, address ^ 0x100000000)
    except Exception as error:
        raise ExportError("Address-dependent source ASM requires native v1 definitions; relocation cannot be encoded") from error
    if relocated != data:
        raise ExportError("Address-dependent source ASM requires native v1 definitions; encoding changes with its origin")
    instructions, size = asm_tools.disassemble(data, address, detail=True)
    if size != len(data):
        raise ExportError("Cannot verify the complete source instruction span")
    for row in instructions:
        insn = row["insn"]
        if insn.group(CS_GRP_BRANCH_RELATIVE) or any(
                op.type == X86_OP_MEM and op.mem.base in (X86_REG_RIP, X86_REG_EIP) for op in insn.operands):
            raise ExportError("Address-dependent source ASM requires native v1 definitions; its write span cannot be preserved across section relocation")


def _fixed_source_bytes(text, address):
    import asm_tools
    from patch_engine import iter_asm_chunks
    result = bytearray()
    try:
        for origin, source, data in iter_asm_chunks(asm_tools, text, address):
            if source is not None:
                _check_source_relocation(source, origin, data)
            result.extend(data)
        if not result:
            raise ExportError("Cannot verify an empty source span")
        return bytes(result)
    except ExportError:
        raise
    except Exception as error:
        raise ExportError(f"Cannot encode source ASM at {address:#x}: {error}") from error


def _simple_patch(doc, image_base, reserved=(), masters=None):
    from reapatch import ReapPatch
    import patch_engine as pe
    for key in ("Verify", "VerifyAlso", "OneShot"):
        if doc.get(key):
            raise ExportError(f"{key}: original v1 cannot preserve this ReaperPy runtime behavior")
    _keys(doc, ("name", "Name", "title", "Title", "author", "Author", "creator", "Creator",
                "info", "Info", "index", "isMasterCode", "isIgnored", "dictionarys", "ImageBase",
                "Verify", "VerifyAlso", "OneShot", "Variables", "variables", "cheats", "Cheats", "items",
                "OriginSource", "originSource", "codes", "Codes"), "Simplified patch")
    variables = _source_variables(doc)
    if not isinstance(variables, list):
        raise ExportError("A source Variables list is required")
    rp = ReapPatch("")
    rp.raw = doc
    for value in variables:
        _keys(value, ("label", "Label", "name", "Name", "id", "Id", "offset", "Offset",
                      "defaultValue", "DefaultValue", "default", "Default", "original", "Original",
                      "newValue", "NewValue", "new", "New", "patched", "Patched", "value", "Value",
                      "aob", "AOB", "signature", "Signature", "aobOffset", "AobOffset"), "Simplified variable")
        for key in ("aob", "AOB", "signature", "Signature"):
            if value.get(key):
                raise ExportError(f"{key}: v1 cannot preserve executable-region search and saved-address fallback; author a native offsetFinder with an explicit section")
        rp._parse_variable(value)
    if rp.origin_source is None:
        rp._parse_root_source(doc)
    rp._finalize()
    if not rp.origin_source:
        raise ExportError("No patch source found")
    # Generic addressed writes also appear in the loader's cave projection.
    addressed = {str(v.get("label") or v.get("Label") or v.get("name") or v.get("Name") or v.get("id") or v.get("Id") or "")
                 for v in variables if ("offset" in v or "Offset" in v)
                 and any(v.get(k) for k in ("newValue", "NewValue", "new", "New", "patched", "Patched", "value", "Value"))}
    rp.labels = [(name, text) for name, text in rp.labels if name not in addressed]
    cave_mode = pe.is_cave_patch(rp)
    if rp.labels and not cave_mode:
        raise ExportError("Cave labels without a runtime cave hook cannot be converted faithfully")
    if cave_mode and len(rp.sites()) != 1:
        raise ExportError("A runtime cave with additional source sites requires native v1 definitions")
    rp.labels.sort(key=lambda item: 0 if item[0] == "OriginTarget" else 1)
    if len({n for n, _ in rp.labels}) != len(rp.labels):
        raise ExportError("Duplicate cave label")
    out, used = [], set(reserved)

    def name_for(stem):
        label, suffix = stem, 2
        while label in used:
            label, suffix = f"{stem}{suffix}", suffix + 1
        used.add(label)
        return label

    renamed = {name: name_for(name) for name, _ in rp.labels}
    main_name = None
    for off, default, new in rp.sites():
        site = image_base + off
        disabled_segments = pe.parse_segments(default, site, image_base)
        disabled = dict(disabled_segments)
        enabled_segments = pe.parse_segments(new, site, image_base)
        if cave_mode and (len(enabled_segments) != 1 or len(disabled_segments) != 1 or enabled_segments[0][0] != site):
            raise ExportError("Cave hook address segments must describe exactly the runtime source site")
        for address, enabled in enabled_segments:
            if address not in disabled:
                raise ExportError(f"Missing authored OFF value at {address:#x}")
            dv = disabled.pop(address)
            label = name_for("OriginSource")
            if main_name is None:
                main_name = label
                renamed["OriginSource"] = label
            old_bytes = _fixed_source_bytes(dv, address)
            if not cave_mode:
                new_bytes = _fixed_source_bytes(enabled, address)
                if len(new_bytes) > len(old_bytes):
                    raise ExportError(f"{label}: ON bytes exceed the authored OFF span")
                new_bytes += b"\x90" * (len(old_bytes) - len(new_bytes))
                entry = _entry(label, old_bytes.hex("-").upper(), new_bytes.hex("-").upper(), 10,
                               True, "0", address - image_base)
            else:
                span = max(5, rp.origin_return_offset)
                if len(old_bytes) != span:
                    raise ExportError("Cave OFF bytes must cover the runtime hook span")
                # Fixed rel32 encoding: a near allocation must not shrink to EB.
                hook = ".byte 0xE9\r\n.long " + rp.labels[0][0] + "-.-4"
                hook += "\r\n" + "\r\n".join(["nop"] * (span - 5)) if span > 5 else ""
                restore = ".byte " + ", ".join(f"0x{byte:02X}" for byte in old_bytes)
                entry = _entry(label, restore, hook, 11, True, "0", address - image_base)
            out.append(entry)
        if disabled:
            raise ExportError("OFF-only address segment has no matching ON segment")
    if not out:
        raise ExportError("No writable source sites")
    if rp.labels:
        renamed["OriginReturn"] = name_for("OriginReturn")
        out.insert(0, _entry(renamed["OriginReturn"], 0, typ=6, base=main_name, offset=rp.origin_return_offset))
        body = []
        for i, (label, text) in enumerate(rp.labels):
            if i:
                body.append(label + ":")
            body.extend(_explicit_numbers(line) for line in pe.cave_asm_lines(text))
        out.append(_entry(renamed[rp.labels[0][0]], "".join(line + "\r\n" for line in body)))
    # One simultaneous substitution avoids renaming an already-renamed symbol.
    symbols = re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(k) for k in sorted(renamed, key=len, reverse=True)) + r")(?![\w.])")
    for value in out:
        if value["type"] == 11:
            for key in ("defaultValue", "newValue"):
                if isinstance(value[key], str):
                    value[key] = symbols.sub(lambda m: renamed[m[0]], value[key])
    _relocations(out, main_name, name_for)
    _check_assembly(dict(name=doc.get("name", doc.get("Name", "Patch")), Variables=out), masters or {},
                    pad_hook=main_name if rp.labels else None, hook_span=rp.origin_return_offset)
    return out


def _relocations(variables, source, name_for):
    import patch_engine as pe
    positive, extra = {}, []
    for value in variables:
        if value["type"] != 11:
            continue
        for key in ("defaultValue", "newValue"):
            text = value[key]
            if not isinstance(text, str):
                continue
            references = {}

            def reference(sign, token):
                delta = int(token, 0) * (-1 if sign == "-" else 1)
                if delta >= 0:
                    if delta not in positive:
                        positive[delta] = name_for("HookReference")
                        extra.append(_entry(positive[delta], 0, typ=6, base=source, offset=delta))
                    return positive[delta]
                # Original v1 accepts .set; newer Phoenix strict activation does
                # not. Negative branch offsets have no portable UInt64 reference.
                if delta not in references:
                    references[delta] = name_for("HookReference")
                return references[delta]

            def rip(match):
                if not match[1]:
                    raise ExportError("Absolute @address relocation needs an authored v1 module reference")
                sign = "-" if "-" in match[1] else "+"
                return f"[rip + {source}{sign}0x{int(match[2], 0):X}]"
            text = pe._RIP_TOKEN.sub(rip, text)
            text = pe._HOOK_REL.sub(lambda m: reference(m[1], m[2]), text)
            if "@" in text:
                raise ExportError("Unsupported ASM relocation token: " + text)
            aliases = [f".set {label}, {source}{'+' if delta >= 0 else '-'}0x{abs(delta):X}"
                       for delta, label in references.items()]
            value[key] = "\r\n".join(aliases + [text])
    variables.extend(extra)


def _section_base(base):
    return bool(re.fullmatch(r"[+-]?\d+", base.strip())) and -2147483648 <= int(base) <= 2147483647


def _validate_references(patch, masters):
    from shnext_asm import dependency
    # MultiTrainer resolves finders before baseId and merges masters first.
    # Native reference values are resolved in client order, not recursively.
    symbols = {v["label"] for v in patch["Variables"]} | masters.keys()
    for value in patch["Variables"]:
        if value["type"] == 11:
            for key in ("defaultValue", "newValue"):
                text = value.get(key)
                if isinstance(text, str):
                    symbols.update(re.findall(r"(?m)^\s*([A-Za-z_.$][\w.$]*)\s*:", text))
    for value in patch["Variables"]:
        if value["type"] == 11:
            for key in ("defaultValue", "newValue"):
                if isinstance(value[key], str):
                    missing = dependency(value[key]) - symbols
                    if missing:
                        raise ExportError(f"{patch['name']}/{value['label']}/{key}: unresolved symbol {', '.join(sorted(missing))} in activation order")
        base = value["baseId"]
        if value["offsetFinder"] is not None or not base or _section_base(base) or base in symbols:
            continue
        if re.fullmatch(r"\+?\d+", base.strip()) and int(base) <= _U64:
            continue  # Original client's UInt64 literal-base fallback.
        raise ExportError(f"{patch['name']}/{value['label']}: missing reference or master {base}")


def _check_assembly(patch, masters, pad_hook=None, hook_span=0):
    """Check syntax/symbols in a reference address layout, without changing Keystone options."""
    variables = {v["label"]: v for v in patch["Variables"]}
    universe = dict(variables, **masters)
    # Masters are already bound by the client. This generated-code syntax probe
    # must not reinterpret native reference values in a synthetic address layout.
    addresses = {name: 0x400000 + i * 0x1000 for i, name in enumerate(masters)}
    resolving = set()

    def address(name):
        if name in addresses:
            return addresses[name]
        if name in resolving:
            raise ExportError(f"{patch['name']}: cyclic variable reference {name}")
        if name not in universe:
            raise ExportError(f"{patch['name']}: missing reference or master {name}")
        resolving.add(name)
        v = universe[name]
        base = v.get("baseId", "")
        if v.get("offsetFinder") is None and base and not _section_base(base):
            result = address(base) + v["offset"]
            if result > _U64:
                raise ExportError(f"{patch['name']}/{name}: wrapped reference offset is not portable")
        elif base or v.get("offsetFinder") is not None:
            result = 0x400000 + v["offset"] if base == "0" else 0x400000 + list(universe).index(name) * 0x1000
        else:
            result = 0x800000 + list(universe).index(name) * 0x10000
        resolving.remove(name)
        addresses[name] = result
        return result

    for name in universe:
        address(name)
    if not any(v["type"] == 11 for v in variables.values()):
        return
    try:
        from keystone import Ks, KS_ARCH_X86, KS_MODE_64
    except (ImportError, OSError) as error:
        raise ExportError("ASM export validation requires the existing keystone-engine dependency") from error

    def assemble(text, origin):
        # Native Reaper numeric literals use hex. The local Python assembler
        # uses decimal; explicit literals keep this probe independent of it.
        lines = [_explicit_numbers(line.split("//")[0], 16) for line in text.splitlines()]
        text = "\n".join(lines)
        defined = set(re.findall(r"(?m)^\s*([A-Za-z_]\w*)\s*:", text))
        for name in sorted(addresses, key=len, reverse=True):
            if name not in defined:
                text = re.sub(r"(?<![\w.])" + re.escape(name) + r"(?![\w.])", hex(addresses[name]), text)
        encoded, _ = Ks(KS_ARCH_X86, KS_MODE_64).asm(text, addr=origin)
        if encoded is None:
            raise ExportError("Assembler produced no output")
        return bytes(encoded)

    for name, value in variables.items():
        if value["type"] != 11:
            continue
        images = {}
        for key in ("defaultValue", "newValue"):
            text = value[key]
            if text:
                try:
                    images[key] = assemble(text, addresses[name])
                except Exception as error:
                    raise ExportError(f"{patch['name']}/{name}/{key}: invalid ASM or unresolved symbol: {error}") from error
        is_source = (value.get("offsetFinder") is not None
                     or bool(value["baseId"] and value["baseId"].isdecimal())
                     or (not value["baseId"] and value["offset"] >= 0x400000))
        if not is_source or value["newValue"] is None:
            continue
        if not images.get("defaultValue") or not images.get("newValue"):
            raise ExportError(f"{patch['name']}/{name}: source needs authored ON and OFF instructions")
        old, new = images["defaultValue"], images["newValue"]
        if name == pad_hook:
            if len(old) != max(5, hook_span):
                raise ExportError(f"{patch['name']}/{name}: OFF instructions do not cover the authored return span")
        if len(old) != len(new):
            raise ExportError(f"{patch['name']}/{name}: ON/OFF instruction lengths differ ({len(new)}/{len(old)})")


def _source_dictionary(value, context):
    _keys(value, ("Label", "items", "id"), context)
    identity = value.get("id")
    if identity is not None:
        try:
            identity = str(UUID(identity))
        except (ValueError, TypeError, AttributeError):
            raise ExportError(f"{context}: invalid dictionary ID") from None
    wire = _dictionary({key: value[key] for key in ("Label", "items") if key in value}, context)
    return identity, wire


def _native_patch(doc, dictionaries):
    _keys(doc, _PATCH_KEYS + ["dictionarys", "researchId"], "Patch")
    if doc.get("researchId") is not None:
        try:
            identity = UUID(doc["researchId"])
            if not identity.int:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ExportError("Patch: invalid research identity") from None
    result = []
    for authored in doc["Variables"]:
        value = copy.deepcopy(authored)
        context = f"{doc.get('name', 'Patch')}/{value.get('label', '?')}"
        identity = value.pop("dicoId", None)
        if "Prop90" in value:
            _boolean(value.pop("Prop90"), context + ".Prop90")
        if value.get("option") is not None:
            _, value["option"] = _source_dictionary(value["option"], context + ".option")
        if identity is not None:
            try:
                identity = str(UUID(identity))
            except (ValueError, TypeError, AttributeError):
                raise ExportError(f"{context}: invalid dictionary ID") from None
            if identity not in dictionaries:
                raise ExportError(f"{context}: missing dictionary ID {identity}")
            option = dictionaries[identity]
            if value.get("option") is not None and value["option"] != option:
                raise ExportError(f"{context}: dictionary ID conflicts with embedded option")
            value["option"] = copy.deepcopy(option)
        result.append(_variable(value, context))
    return result


def _discover_dictionaries(patches, excluded=()):
    folders = set()
    for patch in patches:
        path = getattr(patch, "path", "")
        if path:
            parent = Path(path).absolute().parent
            folders.update((parent / "Dictionary", parent.parent / "Dictionary"))
    result = []
    seen = {os.path.normcase(str(Path(path).resolve())) for path in excluded}
    for folder in sorted(folders):
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.is_file() and path.suffix.lower() == ".dico":
                    identity = os.path.normcase(str(path.resolve()))
                    if identity in seen:
                        continue
                    seen.add(identity)
                    result.append(json.loads(path.read_text(encoding="utf-8-sig")))
    return result


def build_profile(patches, game, title_id, version, process="eboot.bin", credits=None,
                  comment=None, label=None, cover=None, dictionaries=None, image_base=0x400000):
    patches = list(patches)
    image_base = _integer(image_base, "Image base")
    dictionaries = list(dictionaries or [])
    explicit_paths = [item for item in dictionaries if isinstance(item, (str, os.PathLike))]
    supplied = [json.loads(Path(item).read_text(encoding="utf-8-sig")) if isinstance(item, (str, os.PathLike)) else item
                for item in dictionaries]
    entries, all_dictionaries = [], supplied + _discover_dictionaries(patches, explicit_paths)
    attached = []
    for patch in patches:
        for item in getattr(patch, "dictionaries", []) or []:
            if item not in attached:
                attached.append(item)
        doc = patch if isinstance(patch, dict) else getattr(patch, "raw", {})
        all_dictionaries.extend(doc.get("dictionarys", []) if isinstance(doc, dict) else [])
    for item in attached:
        if item not in all_dictionaries:
            all_dictionaries.append(item)
    dictionary_ids = {}
    wire_dictionaries = []
    for item in all_dictionaries:
        identity, wire = _source_dictionary(item, "Global dictionary")
        if identity is not None:
            if identity in dictionary_ids and dictionary_ids[identity] != wire:
                raise ExportError("Conflicting dictionary ID " + identity)
            dictionary_ids[identity] = wire
        wire_dictionaries.append(wire)
    inputs = []
    packaged_positions = set()
    for position, patch in enumerate(patches):
        doc = copy.deepcopy(patch if isinstance(patch, dict) else getattr(patch, "raw", {}))
        if not isinstance(doc, dict) or not doc:
            raise ExportError("Original source document is required")
        name = getattr(patch, "name", None) if not isinstance(patch, dict) else None
        name = name or next((doc[k] for k in ("name", "Name", "title", "Title") if doc.get(k)), "Patch")
        for key in ("shnext", "fusions", "wipAsmText"):
            if key in doc:
                raise ExportError(f"{name}: {key} is not part of original Reaper v1")
        if _boolean(doc.get("isIgnored", False), "isIgnored"):
            continue
        variables = _source_variables(doc)
        native = bool(variables) and all(isinstance(v, dict) and "type" in v for v in variables)
        index = _integer(doc.get("index", 0 if native else position), name + ".index", -2147483648, 2147483647)
        master = _boolean(doc.get("isMasterCode", False), name + ".isMasterCode")
        inputs.append((index, position, name, doc, native, master))
        if getattr(patch, "file_type", None) == "shnext" and getattr(patch, "trainer_metadata", None):
            packaged_positions.add(position)
    # Packaged v1 entries execute in their serialized order. Source projects use index order.
    sources = iter(sorted((row for row in inputs if row[1] not in packaged_positions), key=lambda row: row[0]))
    inputs = [row if row[1] in packaged_positions else next(sources) for row in inputs]
    # Generate private symbols against every authored master name, including
    # masters later in the file. Activation itself only sees preceding masters.
    reserved = {v.get("label", v.get("Label", "")) for row in inputs if row[5]
                for v in _source_variables(row[3]) if isinstance(v, dict)}
    masters = {}
    converted = {}
    for row in sorted(inputs, key=lambda row: not row[5]):
        index, position, name, doc, native, master = row
        try:
            if not native:
                declared = _integer(doc.get("ImageBase", image_base), "ImageBase")
                if declared != image_base:
                    raise ExportError("ImageBase conflicts with the export image base")
                if image_base != 0x400000:
                    raise ExportError("Nondefault image base needs explicit native v1 section addresses")
            output = _native_patch(doc, dictionary_ids) if native else _simple_patch(doc, image_base, reserved, masters)
            author = next((doc[k] for k in ("author", "Author", "creator", "Creator") if k in doc), None if native else "")
            entry = dict(info=doc.get("info", doc.get("Info")), name=name, index=index,
                         author=author, isMasterCode=master, isIgnored=False, Variables=output)
            if master:
                for value in output:
                    masters.setdefault(value["label"], value)
                reserved.update(masters)
            converted[position] = entry
        except (ValueError, TypeError, KeyError) as error:
            raise ExportError(f"{name}: {error}") from error
    entries = [converted[row[1]] for row in inputs]
    # v1 stores an ordered list, not a label-keyed registry; options embed their
    # own dictionary. Repeated labels and repeated dictionaries are meaningful.
    all_dictionaries = wire_dictionaries
    authors = list(dict.fromkeys(p["author"] for p in entries if p["author"])) if credits is None else list(credits)
    profile = dict(Modder=authors, patchEntries=entries, dictionarys=all_dictionaries,
                   label=label, Comment=comment, ProcessName=process, Game=game,
                   Cusa=title_id, Version=version, Cover=cover)
    validate_profile(profile)
    return profile


def validate_profile(profile, check_references=True):
    _keys(profile, _ROOT_KEYS, "Trainer")
    if set(profile) != set(_ROOT_KEYS):
        raise ExportError("Trainer is missing required v1 fields")
    for key in ("label", "Comment", "ProcessName", "Game", "Cusa", "Version", "Cover"):
        _text(profile[key], key)
    if not isinstance(profile["Modder"], list) or any(not isinstance(x, str) for x in profile["Modder"]):
        raise ExportError("Modder must be a list of author names")
    if not isinstance(profile["dictionarys"], list):
        raise ExportError("dictionarys must be a list")
    for item in profile["dictionarys"]:
        _dictionary(item, "Global dictionary")
    patches = profile["patchEntries"]
    if not isinstance(patches, list) or not 1 <= len(patches) <= 10000:
        raise ExportError("Select between 1 and 10000 non-ignored patches")
    masters = {}
    for patch in patches:
        _keys(patch, _PATCH_KEYS, "Patch")
        for key in ("info", "name", "author"):
            _text(patch.get(key), "Patch." + key, key != "name")
        _integer(patch.get("index"), "Patch.index", -2147483648, 2147483647)
        _boolean(patch.get("isMasterCode"), "Patch.isMasterCode")
        _boolean(patch.get("isIgnored"), "Patch.isIgnored")
        if not isinstance(patch.get("Variables"), list) or not patch["Variables"]:
            raise ExportError(f"{patch['name']}: empty variable list")
        labels = set()
        for value in patch["Variables"]:
            _variable(value, f"{patch['name']}/{value.get('label', '?')}")
            label = value["label"]
            if label in labels:
                raise ExportError(f"{patch['name']}: duplicate variable label {label}")
            labels.add(label)
    if not check_references:
        _json(profile)
        return
    from shnext_asm import dependencies
    dependencies(v[key] for p in patches if not p["isIgnored"] for v in p["Variables"]
                 if v["type"] == 11 for key in ("defaultValue", "newValue")
                 if isinstance(v[key], str))
    for patch in patches:
        if patch["isMasterCode"] and not patch["isIgnored"]:
            _validate_references(patch, masters)
            for value in patch["Variables"]:
                masters.setdefault(value["label"], value)
    for patch in patches:
        if not patch["isMasterCode"]:
            _validate_references(patch, masters)
    _json(profile)


def suggested_filename(game, title_id, version, credits=None):
    game_part = (game or "").replace(" ", "-").replace("_", "-")
    # Original libraries find the first underscore token starting CUSA/PPSA.
    if game_part.upper().startswith(("CUSA", "PPSA")):
        game_part = "Game-" + game_part
    authors = "-".join(credits or []).replace("_", "-")
    stem = f"{game_part}_{title_id or ''}_{version or ''}_{authors}"
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", stem).rstrip(" .")
    if stem and stem[0].isdigit():
        stem = "_" + stem
    return stem + ".ShnExt"


def card_document(profile):
    return dict(name=profile["Game"], id=profile["Cusa"], version=profile["Version"],
                process=profile["ProcessName"], credits=profile["Modder"],
                mods=[{"name": p["name"], "memory": []} for p in profile["patchEntries"]])


def export(patches, path, game, title_id, version, process="eboot.bin", credits=None,
           comment=None, label=None, cover=None, dictionaries=None, image_base=0x400000):
    if Path(path).suffix.lower() != ".shnext":
        raise ExportError("Trainer destination must use the .ShnExt extension")
    profile = build_profile(patches, game, title_id, version, process, credits, comment,
                            label, cover, dictionaries, image_base)
    data = encode(profile)
    destination = Path(path).absolute()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".shnext-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if decode(temporary.read_bytes()) != profile:
            raise ExportError("Staged trainer did not match the export snapshot")
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return profile
