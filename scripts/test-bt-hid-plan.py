#!/usr/bin/env python3
"""Resolve HID edits offline and verify the 25G332 PHY, DLE and SDP behavior."""
import argparse
import json
import hashlib
import ctypes as C
import mmap
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--binary", type=Path, default=Path("/usr/sbin/bluetoothd"))
args = parser.parse_args()
fat = args.binary.read_bytes()
assert fat[:4] == bytes.fromhex("cafebabe")
slices = [struct.unpack_from(">IIIII", fat, 8 + 20 * i)
          for i in range(struct.unpack_from(">I", fat, 4)[0])]
_, _, offset, size, _ = next(x for x in slices if x[0] == 0x01000007)
assert offset == 0x4000
native = fat[offset:offset + size]
assert native[:4] == bytes.fromhex("cffaedfe")
commands = {}
pos = 32
for _ in range(struct.unpack_from("<I", native, 16)[0]):
    cmd, size = struct.unpack_from("<II", native, pos)
    commands[cmd] = native[pos:pos + size]
    pos += size
assert uuid.UUID(bytes=commands[0x1B][8:24]) == uuid.UUID("7EF7EF4D-9B0E-355A-BBA8-F34713B2580A")

def patch_bytes(kind, name):
    header = (ROOT / f"tests/bt-page-patches/Hid{kind}25G332.hpp").read_text()
    block = re.search(rf"{name}\[\] \{{(.*?)\}};", header, re.S)[1]
    block = re.sub(r"//[^\n]*", "", block)
    return bytes(int(x, 16) for x in re.findall(r"0x[0-9a-f]{2}", block))


def check_patch(kind, offsets):
    with tempfile.TemporaryDirectory(prefix=f"mtk-hid-{kind.lower()}-") as work:
        obj_path = Path(work) / "patch.o"
        assembly = ROOT / f"tests/bt-page-patches/hid-{kind.lower()}-25G332.S"
        subprocess.run(["xcrun", "clang", "-arch", "x86_64", "-c",
                        str(assembly), "-o", str(obj_path)], check=True)
        obj = obj_path.read_bytes()
        assert struct.unpack_from("<I", obj, 32)[0] == 0x19
        section, relocations = struct.unpack_from("<I8xI", obj, 32 + 72 + 48)
        assert relocations == 0

    replacements = []
    for start, name in zip(offsets, ("Wait", "Trace")):
        original, replacement = patch_bytes(kind, "original" + name), patch_bytes(kind, "replacement" + name)
        installed = native[0x20A000 + start:0x20A000 + start + len(original)]
        assert installed == original, "use a pristine 25G332 image"
        assert obj[section + start:section + start + len(replacement)] == replacement
        replacements.append((start, replacement))
    return replacements


patches = check_patch("Phy", (0x016, 0xDAC)) + check_patch("Dle", (0x022, 0xAFC))

build = subprocess.run(["cargo", "build", "-q", "-p", "mtk-bt", "--example", "hid-plan",
                        "--message-format=json"], cwd=ROOT / "rust", capture_output=True, text=True, check=True)
artifacts = [json.loads(line) for line in build.stdout.splitlines() if line.startswith("{")]
runner = next(a["executable"] for a in artifacts if a.get("executable") and a["target"]["name"] == "hid-plan")

def resolve(path, wanted=7):
    digest = hashlib.sha256(path.read_bytes()).digest()
    out = subprocess.check_output([runner, str(path), str(wanted)], text=True).splitlines()
    assert hashlib.sha256(path.read_bytes()).digest() == digest
    entries = []
    for line in out[1:]:
        group, location, original, replacement = line.split()
        entries.append((int(group), int(location, 16), bytes.fromhex(original), bytes.fromhex(replacement)))
    return int(out[0]), entries

resolved, edits = resolve(args.binary)
assert resolved == 7, resolved
expected = [
    (group, offset + rva, patch_bytes(kind, "original" + part), patch_bytes(kind, "replacement" + part))
    for group, kind, part, rva in [(0,"Phy","Wait",0x20A016),(0,"Phy","Trace",0x20ADAC),
                                   (1,"Dle","Wait",0x20A022),(1,"Dle","Trace",0x20AAFC),
                                   (2,"Sdp","Request",0x240FAC)]
]
assert edits == expected, "Dynamic output differs from the reference edits"
patches = [(location - offset - 0x20A000, replacement) for group, location, _, replacement in edits if group < 2]
dynamic_sdp = edits[-1][3]
for wanted in range(8):
    bits, chosen = resolve(args.binary, wanted)
    assert bits == wanted and chosen == [e for e in expected if wanted & (1 << e[0])]

with tempfile.TemporaryDirectory(prefix="mtk-hid-layout-") as tmp:
    path = Path(tmp) / "fixture"
    def check_image(data, wanted, suffix):
        path.write_bytes(data)
        bits, plan = resolve(path)
        assert bits == wanted, (suffix, bits)
        return plan
    # Move the FAT slice independently of its VM mapping.
    header = struct.pack(">IIIIIII", 0xcafebabe, 1, 0x01000007, 3, 0x8000, len(native), 14)
    moved = header.ljust(0x8000, b"\0") + native
    plan = check_image(moved, 7, "FAT relocation")
    assert plan == [(g, p + 0x4000, a, b) for g, p, a, b in edits]
    # Move the actual PHY routine within its page while keeping its ABI.
    # The fixture is only inspected, never executed.
    moved = bytearray(fat)
    source, target = offset + 0x20ad40, offset + 0x20a200
    routine = bytearray(moved[source:source+258])
    for field in (23,44,60,73,85,111,135,145,158,173,195,202,218,245):
        struct.pack_into("<i", routine, field, struct.unpack_from("<i",routine,field)[0] + source - target)
    moved[source:source+258] = bytes(258)
    moved[target:target+258] = routine
    assert source // 4096 == target // 4096
    plan = check_image(moved, 7, "independent PHY function relocation")
    assert plan[1][1] == target + 108 and plan[0][3] != edits[0][3]
    for rva, expected_mask in [(0x20AD40,6),(0x20AAFC,5),(0x240FAC,3),(0x209F45,4)]:
        data = bytearray(fat); data[offset+rva] ^= 1
        check_image(data, expected_mask, "missing/modified native signature")
    data = bytearray(fat)
    a, b = offset+0x240f54, offset+0x240df0
    data[b:b+177] = data[a:a+177]
    check_image(data, 3, "ambiguous SDP signature")
    data = bytearray(fat); data[offset+0xb1b230+0xc2*24+2] ^= 1
    check_image(data, 5, "wrong command table opcode")
    data = bytearray(fat)
    struct.pack_into("<i", data, offset+0x216748, 0)
    check_image(data, 4, "wrong native callback target")
    data = bytearray(fat)
    struct.pack_into("<i", data, offset+0x242228, 0)
    check_image(data, 3, "SDP state disagreement")
print("PASS: dynamic HID plans reproduce all 25G332 edits, relocate, and disable ambiguous/invalid groups independently")

assert native[0x216747:0x21674C] == bytes.fromhex("e8f937ffff")
assert native[0x209F61:0x209F72] == bytes.fromhex("85d2740d80bb99000000000f84a4000000")
assert native[0x20AE24:0x20AE34] == bytes.fromhex("bfc80000004c89f64489e14589e831c0")
assert native[0x1818EE:0x1818F3] == bytes.fromhex("410fb67e46")
assert native[0x1609CF:0x1609D5] == bytes.fromhex("8b0523179f00")
assert native[0x216429:0x216435] == bytes.fromhex("4889f7e86f9af6ff84c07470")
assert native[0x209E2F:0x209E4B] == bytes.fromhex(
    "488d3591000000bfc20000004c89f24489f94589e031c0e8cd93f6ff")
assert struct.unpack_from("<H", native, 0xB1B230 + 0xC2 * 24 + 2)[0] == 0x2022
assert native[0x20ABCA:0x20ABDA] == bytes.fromhex("66448925322191006644893d2c219100")

# Execute the real readiness helper, including its stack frame and canary,
# with only its external Set PHY and ready targets replaced by recording stubs.
base, span = 0x173000, 0x9E0000
mem = mmap.mmap(-1, span, prot=mmap.PROT_READ | mmap.PROT_WRITE)
addr = C.addressof(C.c_char.from_buffer(mem))
def emit(rva, data):
    mem[rva - base:rva - base + len(data)] = data

def at(rva):
    return addr + rva - base

events = []
submit_result = 0
@C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_uint, C.c_uint, C.c_uint, C.c_uint)
def set_phy(conn, all_phys, tx, rx, options):
    events.append(("set", C.c_int.from_address(conn + 0x84).value, all_phys, tx, rx, options))
    return submit_result

@C.CFUNCTYPE(C.c_int, C.c_uint, C.c_void_p, C.c_void_p, C.c_uint, C.c_uint)
def submit_dle(command, callback, conn, octets, time):
    events.append(("dle", C.c_int.from_address(conn + 0x84).value, command, octets, time))
    C.CFUNCTYPE(None, C.c_uint, C.c_void_p)(callback)(submit_result, conn)
    return submit_result

@C.CFUNCTYPE(None, C.c_void_p, C.c_uint)
def ready(_conn, status):
    events.append(("ready", status))

def stub(rva, callback):
    emit(rva, b"\x48\xb8" + struct.pack("<Q", C.cast(callback, C.c_void_p).value) + b"\xff\xe0")

emit(0x209F45, native[0x209F45:0x20A062])
for start, replacement in patches:
    emit(0x20A000 + start, replacement)
stub(0x20AD40, set_phy)
stub(0x173218, submit_dle)
stub(0x214C10, ready)
emit(0xAA4608, struct.pack("<Q", at(0xAA4700)))
emit(0xAA4700, struct.pack("<Q", 0x1122334455667788))
# Keep the exact return PC used by the checked native features call site.
emit(0x216743, bytes.fromhex("4883ec08") + native[0x216747:0x21674C] + bytes.fromhex("4883c408c3"))
# Execute the actual SDP connect selector, replacing only the continuation
# with a return of the selected MTU. Both modes share that native continuation.
sdp_original = patch_bytes("Sdp", "originalRequest")
sdp_replacement = dynamic_sdp
assert native[0x240FAC:0x240FAC + len(sdp_original)] == sdp_original
assert native[0x2411CD:0x241201] == bytes.fromhex(
    "0fb748586685c97520bf34000000e83fe300004489f166443b30760d"
    "bf34000000e82ce300000fb708488b052b768f006689480e")
assert native[0x241DAB:0x241DC3] == bytes.fromhex(
    "8a490e4c8d7dd0498b17884c0201488b05686a8f008a400f")
def jump(source, target):
    return b"\xe9" + struct.pack("<i", target - source - 5)

emit(0x23FF00, bytes.fromhex("41544889f8") + jump(0x23FF05, 0x240F6A))
emit(0x240F6A, native[0x240F6A:0x240F7D])
emit(0x240F7D, bytes.fromhex("410fb7c4415cc3"))
emit(0x240FAC, sdp_replacement)

# Exercise the original response length checks with a bounded byte stream.
# Exit immediately before the native attribute parser on successful framing.
entry = bytes.fromhex("4156415441554157534989fe")
emit(0x23FF20, entry + jump(0x23FF20 + len(entry), 0x2421EF))
emit(0x2421EF, native[0x2421EF:0x242246])
exit_stream = bytes.fromhex("5b415f415d415c415ec3")
emit(0x242246, bytes.fromhex("4489f8") + exit_stream)
emit(0x24229A, bytes.fromhex("31c0") + exit_stream)
libc = C.CDLL(None, use_errno=True)
assert libc.mprotect(C.c_void_p(addr), C.c_size_t(span), 5) == 0, C.get_errno()
for page in (0xB52000, 0xB1C000, 0xB38000):
    assert libc.mprotect(C.c_void_p(at(page)), C.c_size_t(4096), 3) == 0, C.get_errno()
run = C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_uint, C.c_uint)
features, other = run(at(0x216743)), run(at(0x209F45))

def check(state=2, dle=0, mutual=1, role=0, handle=0x201, backend=0, phy_ready=0, length_ready=0,
          caller=features, max_octets=251, max_time=2120, expected=("set", 4, 3, 0, 0, 0), final_state=4):
    conn = C.create_string_buffer(0x180)
    C.c_uint16.from_buffer(conn).value = handle
    conn[0x46] = bytes([role])
    conn[0x99] = bytes([phy_ready])
    C.c_uint32.from_buffer(conn, 0x88).value = length_ready
    C.c_uint32.from_buffer(conn, 0x84).value = state
    C.c_uint32.from_address(at(0xB520F8)).value = backend
    C.c_uint16.from_address(at(0xB1CD04)).value = max_octets
    C.c_uint16.from_address(at(0xB1CD06)).value = max_time
    events.clear()
    caller(conn, dle, mutual, 0)
    assert events == ([] if expected is None else [expected]), events
    assert C.c_uint32.from_buffer(conn, 0x84).value == final_state

check()
submit_result = 0x95
check()  # A real submission failure leaves readiness in its native wait state.
check(state=4, expected=None)  # duplicate callback
check(dle=1, expected=None)
check(role=1, expected=None)
check(handle=0x0F00, expected=None)
check(backend=1, expected=None)
check(caller=other, expected=None)
check(mutual=0, expected=None, final_state=2)
check(phy_ready=1, expected=None, final_state=2)
dle_request = ("dle", 3, 0xC2, 251, 2120)
submit_result = 0
check(dle=1, mutual=0, expected=dle_request, final_state=3)
submit_result = 0x95
check(dle=1, mutual=0, expected=dle_request, final_state=3)
for case in ({"state": 3}, {"role": 1}, {"handle": 0x0F00}, {"backend": 1},
             {"caller": other}, {"max_octets": 250}, {"max_time": 2119}):
    check(dle=1, mutual=0, expected=None, final_state=3, **case)
check(dle=1, phy_ready=1, expected=None, final_state=3)
check(dle=1, mutual=0, length_ready=1, expected=("ready", 0), final_state=2)
check(dle=1, phy_ready=1, length_ready=1, expected=("ready", 0), final_state=2)
print("PASS: 25G332 image and reference bytes, native stack/ABI, PHY and DLE scope, rejection, duplicate callbacks and early completion")


select_sdp = C.CFUNCTYPE(C.c_uint16, C.c_void_p)(at(0x23FF00))
response_guard = C.CFUNCTYPE(C.c_uint32, C.c_void_p)(at(0x23FF20))
state = C.create_string_buffer(0x60)
C.c_void_p.from_address(at(0xB38828)).value = C.addressof(state)
for flag, mtu, limit in ((0, 576, 544), (1, 1024, 1024)):
    C.c_uint8.from_address(at(0xB38820)).value = flag
    assert select_sdp(state) == mtu
    assert C.c_uint16.from_buffer(state, 0x58).value == limit


def sdp_response(limit, attribute_bytes, available_bytes):
    payload = struct.pack(">H", attribute_bytes) + b"\0" * available_bytes
    data = C.create_string_buffer(payload, len(payload))
    stream = C.create_string_buffer(struct.pack("<QHHHBB", C.addressof(data),
                                                len(data), len(data), 0, 1, 0))
    C.c_uint16.from_buffer(state, 0x0E).value = limit
    return response_guard(stream)


assert sdp_response(256, 530, 531) == 836
assert sdp_response(544, 530, 531) == 0
assert sdp_response(544, 544, 545) == 0
assert sdp_response(544, 545, 546) == 836
assert sdp_response(544, 530, 529) == 829
print("PASS: SDP native mode and limits, 530-byte attributes, oversize and truncated response checks")
