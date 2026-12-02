"""Strip the MethodParameters attribute from compiled classes.

javac 11+ writes MethodParameters for the synthetic outer-instance parameter
(`this$0`, mandated and unnamed) of inner classes. Its name_index is 0, and
d8 (R8 3.x and 8.x in build-tools 30-34 alike) dereferences that null name and
dies with "Cannot invoke String.length() because <parameter1> is null".

Removing the attribute changes nothing observable at runtime: it only feeds
java.lang.reflect.Parameter, which Android does not use for those synthetic
parameters. Everything else in the class file is copied through byte for byte.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

# Constant-pool tags with a fixed payload length (tags 5/6 take two slots).
CP_SIZES = {
    3: 4, 4: 4, 9: 4, 10: 4, 11: 4, 12: 4, 17: 4, 18: 4,
    7: 2, 8: 2, 16: 2, 19: 2, 20: 2,
    15: 3,
}
DROP = "MethodParameters"


class Reader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def u1(self) -> int:
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u2(self) -> int:
        value = struct.unpack_from(">H", self.data, self.pos)[0]
        self.pos += 2
        return value

    def u4(self) -> int:
        value = struct.unpack_from(">I", self.data, self.pos)[0]
        self.pos += 4
        return value

    def take(self, count: int) -> bytes:
        chunk = self.data[self.pos:self.pos + count]
        if len(chunk) != count:
            raise SystemExit("truncated class file")
        self.pos += count
        return chunk


def parse_constant_pool(reader: Reader) -> dict[int, str]:
    count = reader.u2()
    index = 1
    utf8: dict[int, str] = {}
    while index < count:
        tag = reader.u1()
        if tag == 1:
            length = reader.u2()
            utf8[index] = reader.take(length).decode("utf-8", "replace")
        elif tag in (5, 6):
            reader.take(8)
            index += 1          # long/double occupy two slots
        elif tag in CP_SIZES:
            reader.take(CP_SIZES[tag])
        else:
            raise SystemExit(f"unknown constant pool tag {tag} at #{index}")
        index += 1
    return utf8


def copy_attributes(reader: Reader, utf8: dict[int, str]) -> bytes:
    """Copy one attributes table, minus MethodParameters."""
    count = reader.u2()
    kept: list[bytes] = []
    for _ in range(count):
        name_index = reader.u2()
        length = reader.u4()
        body = reader.take(length)
        if utf8.get(name_index) == DROP:
            continue
        kept.append(struct.pack(">HI", name_index, length) + body)
    return struct.pack(">H", len(kept)) + b"".join(kept)


def strip(data: bytes) -> bytes:
    reader = Reader(data)
    if reader.u4() != 0xCAFEBABE:
        raise SystemExit("not a class file")
    reader.pos = 8
    utf8 = parse_constant_pool(reader)
    body_start = reader.pos

    head = data[:body_start]                       # magic, versions, constant pool
    out: list[bytes] = [reader.take(6)]            # access_flags, this, super
    interfaces = reader.u2()
    out.append(struct.pack(">H", interfaces) + reader.take(2 * interfaces))

    for _ in range(2):                             # fields, then methods
        member_count = reader.u2()
        out.append(struct.pack(">H", member_count))
        for _ in range(member_count):
            out.append(reader.take(6))             # access, name, descriptor
            out.append(copy_attributes(reader, utf8))

    out.append(copy_attributes(reader, utf8))      # class attributes
    return head + b"".join(out)


def main() -> None:
    root = Path(sys.argv[1])
    files = sorted(root.rglob("*.class"))
    if not files:
        raise SystemExit(f"no .class files under {root}")
    changed = 0
    for path in files:
        original = path.read_bytes()
        rebuilt = strip(original)
        if rebuilt != original:
            path.write_bytes(rebuilt)
            changed += 1
    print(f"stripped {DROP} from {changed}/{len(files)} classes")


if __name__ == "__main__":
    main()
