"""Native Reaper v1 playback using authored definitions and reversible writes.

Value categories and Reader indirection follow the original MultiTrainer Patch.cs
and Value.cs. Symbols are substituted before assembly to avoid Keystone's external
resolver branch-displacement defect. Authored documents are never mutated.
"""
import base64
import copy
import hashlib
import json
import os
import re

from native_values import encode_value, decode_value, variable_width


class NativeTransactionError(RuntimeError):
    def __init__(self, message, state, restore_confirmed):
        super().__init__(message)
        self.state = state
        self.restore_confirmed = restore_confirmed


class _WriteTransportError(RuntimeError):
    """The backend failed while mutating memory, so a partial write is possible."""


def target_identity(backend):
    """Identify the configured endpoint and process independently of its current PID."""
    port = getattr(backend, "port", None)
    return {"host": str(getattr(backend, "host", "")).strip().rstrip(".").casefold(),
            "port": int(port) if port is not None else None,
            "process": str(getattr(backend, "process_name", "")).strip().casefold()}


def _check_target(backend, state):
    if not state.get("native_v1") or state.get("pid") != getattr(backend, "pid", None):
        raise ValueError("The saved native state belongs to a different process")
    target = target_identity(backend)
    saved = state.get("target")
    if saved is None and target["port"] is None:
        return
    if not isinstance(saved, dict) or {"port": None, **saved} != target:
        raise ValueError("The saved native state belongs to a different target endpoint or process")


def _require_recovery(backend, state):
    state["recovery_required"] = True
    for key, active in _registry(backend).items():
        if active is state:
            backend._native_owned.discard(key)


def variables(rp):
    return getattr(rp, "raw", {}).get("Variables", [])


def is_native_patch(rp):
    entries = variables(rp)
    return bool(entries) and all(isinstance(v, dict) and "type" in v for v in entries)


def _registry(backend):
    target = target_identity(backend)
    identity = (target["host"], target["port"], target["process"], getattr(backend, "pid", None), getattr(backend, "client", None))
    if getattr(backend, "_native_identity", None) != identity:
        backend._native_states = {}
        backend._native_owned = set()
        backend._native_identity = identity
    return backend._native_states


def _key(rp):
    path = getattr(rp, "path", "")
    if not path:
        return id(rp)
    path = os.path.normcase(os.path.realpath(path))
    ordinal = getattr(rp, "entry_ordinal", None)
    return (path, ordinal) if ordinal is not None else (path, rp.raw.get("index", 0), rp.raw.get("name", ""))


def scope(rp):
    path = os.path.normcase(os.path.realpath(getattr(rp, "path", "")))
    return path if os.path.splitext(path)[1].lower() == ".shnext" else os.path.dirname(path)


def active_state(backend, rp):
    return _registry(backend).get(_key(rp))


def _definition(rp):
    return hashlib.sha256(json.dumps(rp.raw, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def adopt_state(backend, rp, state):
    """Recover saved addresses only when process, definition and installed code agree."""
    return verify_state(backend, rp, state)


def reserve_state(backend, state):
    """Keep a missing definition's journal in dependency and overlap checks."""
    _check_target(backend, state)
    key = state.get("patch_key")
    if not isinstance(key, (list, tuple)) or not key or not isinstance(key[0], str):
        raise ValueError("The saved native patch identity is incomplete")
    path = os.path.normcase(os.path.realpath(key[0]))
    key = (path, *key[1:])
    state["patch_key"] = key
    state["scope"] = path if os.path.splitext(path)[1].lower() == ".shnext" else os.path.dirname(path)
    state["recovery_required"] = True
    registry = _registry(backend)
    registry[key] = state
    backend._native_owned.discard(key)
    return state


def verify_state(backend, rp, state):
    """Verify immutable writes, retaining rejected journals as recovery reservations."""
    _check_target(backend, state)
    registry = _registry(backend)
    key = _key(rp)
    identified = "target" in state
    trusted = identified and not state.get("recovery_required") and registry.get(key) is state and key in backend._native_owned
    for previous_key, previous_state in list(registry.items()):
        if previous_state is state and previous_key != key:
            registry.pop(previous_key)
            backend._native_owned.discard(previous_key)
    if not trusted:
        backend._native_owned.discard(key)
    state["patch_key"] = _key(rp)
    state["scope"] = scope(rp)
    registry[key] = state
    try:
        if state.get("definition") != _definition(rp):
            raise ValueError("The authored native patch changed since activation")
        if set(state.get("var_addrs", {})) != {v["label"] for v in variables(rp)}:
            raise ValueError("The saved native variable addresses are incomplete")
        _verify_installed(backend, state, trusted)
    except Exception:
        _require_recovery(backend, state)
        raise
    state["target"] = target_identity(backend)
    return state


def _verify_installed(backend, state, trusted):
    if state.get("phase") in ("installing", "restoring"):
        raise ValueError("An interrupted native transaction requires recovery")
    if any("previous_bytes" in item for item in state["sites"]):
        raise ValueError("An interrupted native value write requires recovery")
    for span in state.get("code_spans", []):
        expected = bytes(span["data"])
        if _read(backend, span["addr"], len(expected)) != expected:
            raise ValueError("The saved native cave code is no longer present in memory")
    for item in state["sites"]:
        # A matching static field or code span cannot identify the lifetime of a process.
        if item.get("kind") != "allocation" or not trusted:
            if _read(backend, item["addr"], len(item["new_bytes"])) != bytes(item["new_bytes"]):
                raise ValueError("The saved native patch is no longer present in memory")
    if state.get("recovery_required"):
        raise ValueError("The native patch requires recovery before continuing")


def _reader(v):
    return (v.get("editor") or {}).get("editType") == 2


def _dynamic(v):
    return not v.get("offsetFinder") and not v.get("baseId") and int(v.get("offset", 0)) < 0x400000


def _dictionary(rp, v):
    if int(v["type"]) != 12:
        return None
    from reapatch import resolve_dictionary
    return resolve_dictionary(rp, v)


def _read(backend, address, size):
    data = backend.read(address, size)
    if data is None or len(data) != size:
        raise RuntimeError(f"Incomplete memory read at {address:#x} ({size} bytes)")
    return bytes(data)


def _write(backend, address, data):
    try:
        accepted = backend.write(address, data)
    except Exception as error:
        raise _WriteTransportError(f"Memory transport write failed at {address:#x}: {error}") from error
    if accepted is False:
        raise _WriteTransportError(f"Memory write rejected at {address:#x}")
    try:
        actual = _read(backend, address, len(data))
    except Exception as error:
        raise RuntimeError(f"Memory write readback failed at {address:#x}: {error}") from error
    if actual != bytes(data):
        raise RuntimeError(f"Memory write verification failed at {address:#x}")


def _checked(address):
    if not 0 < address < 0xFFFFFFFFFFFFFFFF:
        raise ValueError("Variable address is zero or outside the 64-bit address range")
    return address


def _find_aob(backend, finder):
    pattern = base64.b64decode(finder["UniqueAOB"], validate=True)
    mask = (base64.b64decode(finder["Mask"], validate=True)
            if finder.get("Mask") is not None else b"\1" * len(pattern))
    if not pattern or len(mask) != len(pattern) or not any(mask) or any(x not in (0, 1) for x in mask):
        raise ValueError("Invalid native AOB pattern or mask")
    maps = backend.get_maps()
    section = int(finder.get("sectionId", 0))
    if not 0 <= section < len(maps):
        raise ValueError(f"Native AOB section {section} is unavailable")
    start, end = maps[section][:2]
    needle = re.compile(b"".join(re.escape(bytes([byte])) if fixed else b"." for byte, fixed in zip(pattern, mask)), re.DOTALL)
    position = start
    while position < end:
        size = min(0x100000 + len(pattern) - 1, end - position)
        match = needle.search(_read(backend, position, size))
        if match:
            return _checked(position + match.start() + int(finder.get("ptr", 0)))
        position += 0x100000
    raise RuntimeError(f"Native AOB pattern was not found in section {section}")


_TEXT_PARTS = re.compile(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|//[^\r\n]*''')
_BARE_NUMBER = re.compile(r"(?<![\w.])([0-9]+)(?![\w.])")
_MEMORY_SIZE = re.compile(r"\b(byte|word|dword|qword|tbyte|oword|xmmword|ymmword|zmmword)\s*(?=\[)", re.IGNORECASE)
_ABS_MEMORY = re.compile(r"\[\s*(0x[0-9a-fA-F]+(?:\s*[+-]\s*0x[0-9a-fA-F]+)*)\s*\]")
_QUOTED = re.compile(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''')


def _outside_strings(text, transform):
    return "".join(part if index % 2 else transform(part) for index, part in enumerate(_QUOTED.split(text)))


def _absolute_value(text):
    terms = re.findall(r"([+-]?)\s*(0x[0-9a-fA-F]+)", text)
    return sum((-1 if sign == "-" else 1) * int(number, 16) for sign, number in terms)


def _high_memory_assembly(backend, lines, address, external):
    """Resolve RIP operands with real instruction lengths and local branch labels."""
    from patch_engine import asm_to_bytes
    rows = []
    for line in lines:
        declaration = re.match(r"^([A-Za-z_][\w.]*)\s*:\s*(.*)$", line)
        if declaration:
            rows.append((declaration[1], ""))
            if declaration[2]:
                rows.append((None, declaration[2]))
        else:
            rows.append((None, line))
    sizes = [0 if name else 16 for name, _ in rows]
    for _ in range(32):
        symbols = dict(external)
        position = address
        for (name, _), size in zip(rows, sizes):
            if name:
                symbols[name] = position
            position += size
        matcher = re.compile(r"(?<![\w.])(" + "|".join(re.escape(k) for k in sorted(symbols, key=len, reverse=True)) + r")(?![\w.])") if symbols else None
        blobs = []
        position = address
        for name, text in rows:
            if name:
                blobs.append(b"")
                continue
            if matcher:
                text = _outside_strings(text, lambda part: matcher.sub(lambda m: hex(symbols[m[1]]), part))
            targets = [_absolute_value(m[1]) for m in _ABS_MEMORY.finditer(text)]
            if targets:
                probe = _ABS_MEMORY.sub("[rip+0]", text)
                length = len(asm_to_bytes(backend, probe, position))
                def operand(match):
                    displacement = _absolute_value(match[1]) - position - length
                    if not -(2**31) <= displacement < 2**31:
                        raise ValueError("Native memory operand is outside the RIP-relative instruction range")
                    return "[rip" + ("+" if displacement >= 0 else "-") + hex(abs(displacement)) + "]"
                text = _ABS_MEMORY.sub(operand, text)
            blob = asm_to_bytes(backend, text, position)
            blobs.append(blob)
            position += len(blob)
        actual = [len(blob) for blob in blobs]
        if actual == sizes:
            return b"".join(blobs)
        sizes = actual
    raise RuntimeError("Native RIP-relative assembly did not converge")


def _assembly(backend, text, address, symbols):
    from patch_engine import asm_to_bytes
    text = text or ""
    local = set(re.findall(r"(?m)^\s*([A-Za-z_][\w.]*)\s*:", text))
    usable = {key: value for key, value in symbols.items() if key not in local}
    matcher = (re.compile(r"(?<![\w.])(" + "|".join(re.escape(k) for k in sorted(usable, key=len, reverse=True)) + r")(?![\w.])")
               if usable else None)
    lines = []
    for line in text.splitlines():
        line = _TEXT_PARTS.sub(lambda m: m[1] or "", line).strip()
        if not line or line.startswith((";", "#")):
            continue
        nops = re.fullmatch(r"nop\s*:\s*([0-9]+)", line, re.IGNORECASE)
        if nops:
            count = int(nops[1])
            if count > 0x100000:
                raise ValueError("Native nop count is too large")
            lines.extend(["nop"] * count)
            continue
        # Original trainers also use NASM-style sizes without Intel's ptr token.
        line = _outside_strings(line, lambda part: _MEMORY_SIZE.sub(r"\1 ptr ", part))
        # The original assembler interprets unprefixed numbers in base 16.
        line = _outside_strings(line, lambda part: _BARE_NUMBER.sub(lambda m: "0x" + m[1], part))
        if matcher:
            line = _outside_strings(line, lambda part: matcher.sub(lambda m: hex(usable[m[1]]), part))
        # Keystone treats an absolute MOV load into most registers as a raw
        # RIP displacement. The no-index SIB form expresses the intended address.
        line = _outside_strings(line, lambda part: _ABS_MEMORY.sub(
                      lambda m: "[riz*1+" + hex(_absolute_value(m[1])) + "]" if 0 <= _absolute_value(m[1]) <= 0x7FFFFFFF else m[0], part))
        lines.append(line)
    if any(_ABS_MEMORY.search(line) for line in lines):
        return _high_memory_assembly(backend, lines, address, symbols)
    data = asm_to_bytes(backend, "\n".join(lines), address)
    if lines and not data:
        raise RuntimeError("Native assembler returned no bytes")
    return data


def _resolve(v, symbols, backend):
    if v.get("offsetFinderPtr") is not None:
        raise ValueError("The original v1 file cannot supply a persisted pointer chain")
    finder = v.get("offsetFinder")
    if finder:
        return _find_aob(backend, finder)
    base = str(v.get("baseId") or "")
    offset = int(v.get("offset", 0))
    if not base:
        if _dynamic(v):
            return symbols[v["label"]]
        return _checked(offset)
    if base in symbols:
        return _checked(symbols[base] + offset)
    if base.lower().startswith("0x"):
        return _checked(int(base, 16) + offset)
    if re.fullmatch(r"[0-9]+", base):
        section = int(base)
        maps = backend.get_maps()
        if not 0 <= section < len(maps):
            raise ValueError(f"Variable section {section} is unavailable")
        return _checked(maps[section][0] + offset)
    raise KeyError(base)


def _resolve_all(entries, symbols, backend, masters):
    resolved = {}
    pending = list(entries)
    while pending:
        deferred = []
        for v in pending:
            try:
                address = _resolve(v, symbols, backend)
            except KeyError:
                deferred.append(v)
            else:
                resolved[v["label"]] = address
                symbols[v["label"]] = masters.get(v["label"], address)
        if len(deferred) == len(pending):
            names = ", ".join(v["label"] + " -> " + str(v.get("baseId")) for v in deferred)
            raise ValueError("Unresolved or cyclic variable references. Enable required masters first: " + names)
        pending = deferred
    return resolved


def _value(rp, v, dynamic):
    # Reader control values belong to the pointed-to value, never the pointer slot.
    if not _reader(v) and v["label"] in getattr(rp, "var_values", {}):
        return rp.var_values[v["label"]]
    if not dynamic and v.get("newValue") is not None:
        return v["newValue"]
    return v.get("defaultValue")


def _record_partial(backend, item, before, target):
    """Only a failed write can establish an exact partial snapshot for recovery."""
    try:
        current = _read(backend, item["addr"], len(target))
    except Exception:
        return
    if all(byte in (old, new) for byte, old, new in zip(current, before, target)):
        item["partial_bytes"] = current


def _restore(backend, writes, mutable_allocations=False, code_spans=(), require_installed=False, prepare=None):
    errors = []
    pending = []
    restored_site = None
    for item in writes:
        try:
            original = bytes(item["original_bytes"])
            expected = bytes(item["new_bytes"])
            current = _read(backend, item["addr"], len(original))
            if current == original:
                if original != expected:
                    restored_site = item["addr"]
                continue
            if require_installed and current != expected:
                raise ValueError(f"Native restore conflict: installed bytes do not match at {item['addr']:#x}")
            allocation = item.get("kind") == "allocation"
            if allocation and mutable_allocations:
                for span in code_spans:
                    offset = span["addr"] - item["addr"]
                    if 0 <= offset and offset + len(span["data"]) <= len(current):
                        actual = current[offset:offset + len(span["data"])]
                        prior = original[offset:offset + len(span["data"])]
                        if actual not in (prior, bytes(span["data"])):
                            raise ValueError(f"Native cave code changed at {span['addr']:#x}")
            elif current not in (expected, item.get("partial_bytes"), item.get("previous_bytes")):
                raise ValueError(f"Native restore conflict: memory changed at {item['addr']:#x}")
            pending.append((item, current))
        except Exception as error:
            errors.append(str(error))
    if require_installed and pending and restored_site is not None:
        errors.append(f"Native restore conflict: installed bytes do not match at {restored_site:#x}")
    if errors:
        return errors
    if pending and prepare:
        prepare(pending)
    for item, current in reversed(pending):
        if errors and item.get("kind") == "allocation":
            continue
        try:
            latest = _read(backend, item["addr"], len(item["original_bytes"]))
            if latest == bytes(item["original_bytes"]):
                continue
            if latest != current:
                raise ValueError(f"Native restore conflict: memory changed at {item['addr']:#x}")
            item.pop("partial_bytes", None)
            _write(backend, item["addr"], item["original_bytes"])
        except _WriteTransportError as error:
            _record_partial(backend, item, current, bytes(item["original_bytes"]))
            errors.append(str(error))
        except Exception as error:
            errors.append(str(error))
    return errors


def apply(backend, rp, hook_addr, size_hint=0x4000, persist=None):
    registry = _registry(backend)
    if any(state.get("recovery_required") for state in registry.values()):
        raise ValueError("Restore the native patch requiring recovery before activating another patch")
    if _key(rp) in registry:
        raise ValueError("This native patch is already active")
    if rp.raw.get("isIgnored"):
        raise ValueError("This patch is marked ignored")
    entries = variables(rp)
    names = [v.get("label") for v in entries]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise ValueError("Native variables require nonempty unique labels")
    symbols = {}
    for key, state in registry.items():
        if state["master"] and state.get("scope", scope(rp)) == scope(rp):
            try:
                _check_target(backend, state)
                _verify_installed(backend, state, key in backend._native_owned)
            except Exception:
                _require_recovery(backend, state)
                raise
            for name, value in state["native_symbols"].items():
                symbols.setdefault(name, value)
    master_symbols = dict(symbols)
    allocated = [v for v in entries if _dynamic(v)]
    code = [v for v in allocated if int(v["type"]) == 11]
    data = [v for v in allocated if int(v["type"]) != 11]
    external = [v for v in entries if v not in allocated]
    for v in entries:
        if not 0 <= int(v["type"]) <= 12:
            raise ValueError("The variable type is outside original Reaper v1")
        if v.get("offsetFinderPtr") is not None:
            raise ValueError("The original v1 file cannot supply a persisted pointer chain")
    local = {}
    for v in external:
        if v.get("offsetFinder"):
            address = _find_aob(backend, v["offsetFinder"])
            local[v["label"]] = address
            symbols[v["label"]] = master_symbols.get(v["label"], address)
    references = [v for v in external if not v.get("offsetFinder")]
    inline = []
    for v in code:
        text = v.get("defaultValue") or ""
        for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.]*)\s*:", text):
            name = match[1]
            if name.lower() == "nop":
                continue
            if name in names or any(item[0] == name for item in inline):
                raise ValueError("Duplicate native ASM label " + name)
            inline.append((name, v["label"], text[:match.start()]))
            symbols[name] = 0
    cave = backend.find_cave(hook_addr, size_hint) if allocated else None
    if cave:
        for state in registry.values():
            start = state.get("cave_addr")
            if start and cave < start + state["cave_region_size"] and start < cave + size_hint:
                raise RuntimeError("The selected native allocation overlaps an active patch")
    blobs = {}
    lengths = {v["label"]: 16 for v in code}
    for v in data:
        option = _dictionary(rp, v)
        value = _value(rp, v, True)
        width = variable_width(v, option)
        blob = encode_value(int(v["type"]), value, option=option) if value is not None else bytes(width)
        if len(blob) > width:
            raise ValueError(v["label"] + ": initial value exceeds the authored storage width")
        blobs[v["label"]] = blob.ljust(width, b"\0")
        lengths[v["label"]] = width
    # Iterate packed layout until every branch length and variable address agrees.
    for _ in range(32):
        previous_symbols = dict(symbols)
        position = cave or 0
        for v in code + data:
            local[v["label"]] = position
            symbols[v["label"]] = master_symbols.get(v["label"], position)
            position += lengths[v["label"]]
        if cave and position - cave > size_hint:
            raise ValueError("The native patch exceeds its allocation")
        local.update(_resolve_all(references, symbols, backend, master_symbols))
        for name, owner, prefix in inline:
            address = local[owner] + len(_assembly(backend, prefix, local[owner], symbols))
            local[name] = address
            symbols[name] = master_symbols.get(name, address)
        changed = False
        for v in code:
            blob = _assembly(backend, v.get("defaultValue"), local[v["label"]], symbols)
            changed |= len(blob) != lengths[v["label"]]
            lengths[v["label"]] = len(blob)
            blobs[v["label"]] = blob
        if not changed and symbols == previous_symbols:
            break
    else:
        raise RuntimeError("Native assembly layout did not converge")
    writes = []
    if cave:
        payload = b"".join(blobs[v["label"]] for v in code + data)
        writes.append({"addr": cave, "new_bytes": payload, "kind": "allocation"})
    sources = []
    for v in external:
        if _reader(v) or (v.get("baseId") and not str(v["baseId"]).isdigit() and not v.get("isStatic")):
            continue
        typ = int(v["type"])
        value = _value(rp, v, False)
        if value is None:
            continue
        addr = local[v["label"]]
        if typ == 11:
            if v.get("newValue") is None:
                continue
            before = _assembly(backend, v.get("defaultValue"), addr, symbols)
            after = _assembly(backend, value, addr, symbols)
            size = len(before) or len(after)
            if len(after) > size:
                raise ValueError(v["label"] + ": replacement code is larger than the original code")
            sources.append({"addr": addr, "new_bytes": after.ljust(size, b"\x90"), "kind": "source"})
        else:
            blob = encode_value(typ, value, option=_dictionary(rp, v))
            width = variable_width(v, _dictionary(rp, v))
            if len(blob) > width:
                raise ValueError(v["label"] + ": value exceeds the authored storage width")
            writes.append({"addr": addr, "new_bytes": blob, "kind": "static"})
    writes += sources
    # Capture every original before the first write; partial failures are journaled too.
    intervals = []
    for item in writes:
        start, end = item["addr"], item["addr"] + len(item["new_bytes"])
        if any(start < b and a < end for a, b in intervals):
            raise ValueError("Native patch writes overlap")
        intervals.append((start, end))
        for state in registry.values():
            if any(start < s["addr"] + len(s["new_bytes"]) and s["addr"] < end for s in state["sites"]):
                raise ValueError("Native patch write overlaps an active patch")
        item["original_bytes"] = _read(backend, start, len(item["new_bytes"]))
    published = {name: address for name, address in local.items() if name not in master_symbols}
    used_masters = set()
    for v in entries:
        if v.get("baseId") in master_symbols:
            used_masters.add(v["baseId"])
        if int(v["type"]) == 11:
            text = "\n".join(str(v.get(k) or "") for k in ("defaultValue", "newValue"))
            text = _TEXT_PARTS.sub(lambda m: m[1] or "", text)
            used_masters.update(name for name in master_symbols if
                                re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w.])", text))
    first = sources[0] if sources else (writes[0] if writes else {"addr": hook_addr, "new_bytes": b"", "original_bytes": b""})
    state = {"hook_addr": first["addr"], "cave_addr": cave, "cave_region_size": size_hint,
             "size": sum(len(s["new_bytes"]) for s in sources), "original_bytes": first["original_bytes"],
             "new_bytes": first["new_bytes"], "sites": writes, "simple": True, "native": True,
             "native_v1": True, "var_addrs": {name: local[name] for name in names}, "native_symbols": published, "master": bool(rp.raw.get("isMasterCode")),
             "master_dependencies": sorted(used_masters), "patch_key": _key(rp),
             "scope": scope(rp),
             "pid": getattr(backend, "pid", None), "target": target_identity(backend), "definition": _definition(rp),
             "code_spans": [{"addr": local[v["label"]], "data": blobs[v["label"]]} for v in code]}
    state["phase"] = "installing"
    if persist:
        try:
            persist(state)
        except Exception as error:
            raise NativeTransactionError(f"Native recovery journal could not be saved: {error}", state, True) from error
    done = []
    try:
        if cave:
            backend.set_rwx(cave, size_hint)
        for item in writes:
            if _read(backend, item["addr"], len(item["original_bytes"])) != item["original_bytes"]:
                raise ValueError(f"Native activation conflict: memory changed at {item['addr']:#x}")
            done.append(item)
            try:
                _write(backend, item["addr"], item["new_bytes"])
            except _WriteTransportError:
                _record_partial(backend, item, item["original_bytes"], item["new_bytes"])
                raise
        state.pop("phase")
        if persist:
            try:
                persist(state)
            except Exception as error:
                raise RuntimeError(f"Native recovery journal could not be saved: {error}") from error
    except Exception as error:
        failures = _restore(backend, done)
        if failures:
            state["phase"] = "installing"
            state["sites"] = done
            registry[_key(rp)] = state
            _require_recovery(backend, state)
        raise NativeTransactionError(str(error) + ("; rollback failed: " + "; ".join(failures) if failures else ""), state, not failures) from error
    registry[_key(rp)] = state
    backend._native_owned.add(_key(rp))
    return state


def deactivate(backend, rp, state, persist=None):
    registry = _registry(backend)
    _check_target(backend, state)
    if state.get("master"):
        names = set(state["native_symbols"])
        if any(other is not state and other.get("scope", scope(rp)) == scope(rp) and
               names.intersection(other.get("master_dependencies", ())) for other in registry.values()):
            raise ValueError("Disable dependent patches before this master")
    trusted = ("target" in state and not state.get("recovery_required") and
               registry.get(_key(rp)) is state and _key(rp) in backend._native_owned)
    interrupted = state.get("phase") in ("installing", "restoring") or any(
        "previous_bytes" in item or "partial_bytes" in item for item in state["sites"])

    def prepare(pending):
        if state.get("phase") == "restoring":
            return
        prior = copy.deepcopy(state) if persist else None
        state["phase"] = "restoring"
        if trusted:
            # Preserve the exact live allocation for a restart midway through restore.
            for item, observed in pending:
                if item.get("kind") == "allocation":
                    item["new_bytes"] = observed
        if persist:
            try:
                persist(state)
            except Exception as error:
                state.clear()
                state.update(prior)
                raise NativeTransactionError(f"Native recovery journal could not be saved: {error}", state, False) from error

    errors = _restore(backend, state["sites"], trusted, state.get("code_spans", ()),
                      require_installed=not (trusted or interrupted), prepare=prepare)
    if errors:
        _require_recovery(backend, state)
        raise NativeTransactionError("Native patch restore failed: " + "; ".join(errors), state, False)
    registry.pop(_key(rp), None)
    backend._native_owned.discard(_key(rp))
    return True


def _control(backend, rp, state, label):
    v = next((v for v in variables(rp) if v.get("label") == label), None)
    if v is None:
        raise ValueError("Unknown variable " + label)
    if active_state(backend, rp) is not state or state.get("recovery_required"):
        raise ValueError("The native patch has no healthy active runtime state")
    verify_state(backend, rp, state)
    address = state["var_addrs"][label]
    typ = int(v["type"])
    if _reader(v):
        if typ not in (5, 6):
            raise ValueError("Original v1 Readers require a UInt32 or UInt64 pointer slot")
        address = _checked(decode_value(typ, _read(backend, address, variable_width(v))))
        typ = int(v["editor"]["varType"])
    return v, address, typ


def read_variable(backend, rp, state, label):
    v, address, typ = _control(backend, rp, state, label)
    return decode_value(typ, _read(backend, address, variable_width(v, _dictionary(rp, v), typ)))


def write_variable(backend, rp, state, label, value, persist=None):
    v, address, typ = _control(backend, rp, state, label)
    option = _dictionary(rp, v)
    data = encode_value(typ, value, option=option)
    width = variable_width(v, option, typ)
    if len(data) > width:
        raise ValueError("The value exceeds the variable storage width")
    before = None
    updates = []
    for other in _registry(backend).values():
        for item in other["sites"]:
            start, end = item["addr"], item["addr"] + len(item["new_bytes"])
            offset = address - start
            overlaps = address < end and start < address + len(data)
            if overlaps and (other is not state or offset < 0):
                raise ValueError("The variable write overlaps another active patch site")
            if other is state and 0 <= offset < len(item["new_bytes"]):
                installed = bytes(item["new_bytes"])
                previous = _read(backend, start, max(len(installed), offset + len(data)))
                mutable = item.get("kind") == "allocation" and _key(rp) in backend._native_owned
                if not mutable and previous[:len(installed)] != installed:
                    _require_recovery(backend, state)
                    raise NativeTransactionError(f"Native variable conflict: memory changed at {start:#x}", state, False)
                before = previous[offset:offset + len(data)]
                original = bytes(item["original_bytes"]) + previous[len(installed):]
                current = bytearray(previous)
                current[offset:offset + len(data)] = data
                updates.append((item, original, bytes(current), previous))
    if before is None:
        before = _read(backend, address, len(data))
    unchanged_allocations = [(item, _read(backend, item["addr"], len(item["new_bytes"])))
                             for item in state["sites"] if item.get("kind") == "allocation" and
                             not any(item is changed for changed, _, _, _ in updates)]
    if _key(rp) not in backend._native_owned:
        for item, observed in unchanged_allocations:
            if observed != bytes(item["new_bytes"]):
                _require_recovery(backend, state)
                raise NativeTransactionError(f"Native variable conflict: memory changed at {item['addr']:#x}", state, False)
    prior = copy.deepcopy(state)
    control = {"addr": address, "original_bytes": before, "new_bytes": data,
               "previous_bytes": before, "kind": "control"}
    for item, original, current, previous in updates:
        item.update(original_bytes=original, new_bytes=current, previous_bytes=previous)
        item.pop("partial_bytes", None)
    for item, observed in unchanged_allocations:
        item["previous_bytes"] = observed
    if not updates:
        state["sites"].append(control)
    if persist:
        try:
            persist(state)
        except Exception as error:
            state.clear()
            state.update(prior)
            raise NativeTransactionError(f"Native recovery journal could not be saved: {error}", state, True) from error
    try:
        check_addr, expected = (updates[0][0]["addr"], updates[0][3]) if updates else (address, before)
        if _read(backend, check_addr, len(expected)) != expected:
            raise ValueError(f"Native variable conflict: memory changed at {address:#x}")
    except Exception as error:
        # No write was attempted. Withdraw the prepared value and keep the last
        # observed allocation bytes, including game changes before the Set.
        snapshots = {item["addr"]: observed for item, observed in unchanged_allocations}
        for item, _, _, observed in updates:
            if item.get("kind") == "allocation":
                snapshots[item["addr"]] = observed
        state.clear()
        state.update(prior)
        for item in state["sites"]:
            if item["addr"] in snapshots:
                item["new_bytes"] = snapshots[item["addr"]][:len(item["new_bytes"])]
        _require_recovery(backend, state)
        if persist:
            try:
                persist(state)
            except Exception as save_error:
                raise NativeTransactionError(f"{error}; recovery journal: {save_error}", state, False) from error
        raise NativeTransactionError(str(error), state, False) from error
    try:
        try:
            _write(backend, address, data)
        except _WriteTransportError:
            _record_partial(backend, control, before, data)
            raise
        for item, _, _, _ in updates:
            item.pop("previous_bytes", None)
        for item, _ in unchanged_allocations:
            item.pop("previous_bytes", None)
        if not updates:
            state["sites"].remove(control)
        if persist:
            try:
                persist(state)
            except Exception as error:
                raise RuntimeError(f"Native recovery journal could not be saved: {error}") from error
    except Exception as error:
        failures = _restore(backend, [control])
        if failures:
            for item, _, current, previous in updates:
                item["previous_bytes"] = previous
                if "partial_bytes" in control:
                    snapshot = bytearray(current)
                    offset = address - item["addr"]
                    snapshot[offset:offset + len(data)] = control["partial_bytes"]
                    item["partial_bytes"] = bytes(snapshot)
            for item, observed in unchanged_allocations:
                item["previous_bytes"] = observed
            if not updates and control not in state["sites"]:
                state["sites"].append(control)
        else:
            state.clear()
            state.update(prior)
        if failures:
            _require_recovery(backend, state)
        if persist:
            try:
                persist(state)
            except Exception as journal_error:
                failures.append("recovery journal: " + str(journal_error))
        if failures:
            _require_recovery(backend, state)
            raise NativeTransactionError(f"{error}; variable rollback failed: {'; '.join(failures)}", state, False) from error
        raise NativeTransactionError(str(error), state, True) from error
    rp.var_values[label] = value
    return decode_value(typ, data)
