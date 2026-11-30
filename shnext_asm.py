"""Legacy ASM dependency collection in an isolated Keystone process."""
from collections import OrderedDict
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


_COMMENT = re.compile(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|//.*''')
_MEMORY_SIZE = re.compile(r"\b(byte|word|dword|qword|tbyte|oword|xmmword|ymmword|zmmword)\s*(?=\[)", re.IGNORECASE)
_QUOTED = re.compile(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''')
_CACHE = OrderedDict()
_CACHE_LIMIT = 32768


def dependencies(texts):
    """Return assembler-resolved identifiers without changing the caller's radix."""
    texts = list(texts)
    missing = list(dict.fromkeys(text for text in texts if text not in _CACHE))
    if missing:
        with tempfile.TemporaryDirectory(prefix="reaperpy-asm-") as folder:
            source, output = Path(folder) / "input.json", Path(folder) / "output.json"
            source.write_text(json.dumps(missing), encoding="utf-8")
            command = ([sys.executable, "--shnext-asm-worker"] if getattr(sys, "frozen", False)
                       else [sys.executable, "-B", "-m", "shnext_asm"])
            try:
                result = subprocess.run(command + [str(source), str(output)],
                                        cwd=Path(__file__).resolve().parent,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=10,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired) as error:
                raise ValueError(f"Legacy ASM dependency worker unavailable: {error}") from error
            if result.returncode or not output.is_file():
                raise ValueError("Legacy ASM dependency worker failed")
            if output.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("Legacy ASM dependency result exceeds the size limit")
            records = json.loads(output.read_text(encoding="utf-8"))
            if len(records) != len(missing):
                raise ValueError("Legacy ASM dependency worker returned an incomplete result")
            for text, record in zip(missing, records):
                if "error" in record:
                    raise ValueError(f"Cannot validate native ASM dependencies: {record['error']}")
                _CACHE[text] = frozenset(record["symbols"])
    result = [_CACHE[text] for text in texts]
    for text in texts:
        _CACHE.move_to_end(text)
    while len(_CACHE) > _CACHE_LIMIT:
        _CACHE.popitem(last=False)
    return result


def dependency(text):
    return dependencies([text])[0]


def _collect(text):
    from keystone import Ks, KS_ARCH_X86, KS_MODE_64
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        if line.lower().startswith("nop:"):
            count = int(line.split(":")[1], 10)
            if count > 1000000:
                raise ValueError("nop count exceeds the dependency probe limit")
            lines.extend(["nop"] * max(0, count))
        else:
            line = _COMMENT.sub(lambda match: match[1] or "", line)
            # Original NASM-style memory sizes omit Intel's ptr token.
            lines.append("".join(part if index % 2 else _MEMORY_SIZE.sub(r"\1 ptr ", part)
                                 for index, part in enumerate(_QUOTED.split(line))))
    if not lines:
        return set()
    symbols = set()

    def resolve(name, value):
        symbols.add(name.decode("utf-8"))
        value[0] = 0
        return True

    assembler = Ks(KS_ARCH_X86, KS_MODE_64)
    assembler.sym_resolver = resolve
    code, _ = assembler.asm("\n".join(lines), addr=0)
    if code is None:
        raise ValueError("assembler returned no result")
    return symbols


def worker():
    source, output = map(Path, sys.argv[-2:])
    records = []
    for text in json.loads(source.read_text(encoding="utf-8")):
        try:
            records.append({"symbols": sorted(_collect(text))})
        except Exception as error:
            records.append({"error": str(error)})
    output.write_text(json.dumps(records), encoding="utf-8")


if __name__ == "__main__":
    worker()
