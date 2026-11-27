#!/usr/bin/env python3
"""Exercise the actual port wake policy and diagnostics against a mock xHCI BAR."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
loader = (root / 'kext/BT/BtLoader.cpp').read_text()
header = (root / 'kext/BT/BtLoader.hpp').read_text()


def function(name):
    at = loader.index(f'void MtkWirelessBTLoader::{name}(')
    end = loader.index('{', at)
    depth = 1
    while depth:
        end += 1
        depth += (loader[end] == '{') - (loader[end] == '}')
    return loader[at:end + 1]


mock = r'''
#include <array>
#include <cassert>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>

std::string lastLog;
void BTLog(const char *fmt, ...) {
    char buffer[256]; va_list args;
    va_start(args, fmt);
    vsnprintf(buffer, sizeof(buffer), fmt, args);
    va_end(args);
    lastLog = buffer;
}
struct OSData {
    uint32_t portNumber = 1, size = 4;
    size_t getLength() const { return size; }
    const void *getBytesNoCopy() const { return &portNumber; }
};
#define OSDynamicCast(type, ptr) static_cast<type *>(ptr)
struct OSNumber {
    static inline bool fail = false;
    static OSNumber *withNumber(uint64_t value, int bits) {
        assert(value == 1 && bits == 32);
        return fail ? nullptr : new OSNumber;
    }
    void release() { delete this; }
};
#define OSSafeReleaseNULL(ptr) do { if (ptr) { (ptr)->release(); (ptr) = nullptr; } } while (0)
struct IOMemoryMap {
    std::array<uint32_t, 0x600 / 4> bar {};
    int releases = 0;
    uintptr_t getVirtualAddress() { return reinterpret_cast<uintptr_t>(bar.data()); }
    size_t getLength() { return sizeof(bar); }
    void release() { ++releases; }
    uint32_t &portsc() { return bar[0x440 / 4]; }
};
struct IOService {
    IOService *provider = nullptr;
    OSData *number = nullptr;
    IOMemoryMap *map = nullptr;
    bool pci = false, rejectPolicy = false;
    unsigned policyCalls = 0, mapCalls = 0;
    std::map<std::string, uint32_t> numbers;
    std::map<std::string, std::string> strings;
    IOService *getProvider() { return provider; }
    const void *metaCast(const char *name) { return pci && !strcmp(name, "IOPCIDevice") ? this : nullptr; }
    OSData *getProperty(const char *key) { assert(!strcmp(key, "usb-port-number")); return number; }
    IOMemoryMap *mapDeviceMemoryWithIndex(unsigned index) { assert(index == 0); ++mapCalls; return map; }
    bool setProperty(const char *key, OSNumber *) {
        assert(!strcmp(key, "UsbHostControllerPortWakeSourcesPolicy"));
        ++policyCalls;
        return !rejectPolicy;
    }
    bool setProperty(const char *key, uint64_t value, unsigned bits) {
        assert(bits == 32); numbers[key] = value; return true;
    }
    bool setProperty(const char *key, const char *value) { strings[key] = value; return true; }
};
struct MtkWirelessBTLoader : IOService {
    IOService *m_device;
'''

test = r'''
int main() {
    constexpr uint32_t hs = 1 | (1u << 9) | (3u << 10);
    constexpr uint32_t wake = 7u << 25;
    constexpr uint32_t neutral = hs | (1u << 14);
    constexpr uint32_t action = 1u << 1 | 1u << 4 | 1u << 16 | 1u << 17 | 1u << 31;
    for (unsigned scenario = 0; scenario < 11; ++scenario) {
        IOService device, port, controller, pci;
        OSData number;
        IOMemoryMap map;
        map.bar[0] = 0x40;
        map.bar[1] = 1u << 24;
        map.portsc() = neutral | wake | action;
        device.provider = &port;
        port.provider = &controller;
        controller.provider = &pci;
        pci.pci = true;
        pci.map = &map;
        port.number = &number;
        MtkWirelessBTLoader loader;
        loader.m_device = &device;
        const char *check = "not-read";
        const char *outcome = "";
        switch (scenario) {
        case 0: device.provider = nullptr; outcome = "no-port"; break;
        case 1: pci.pci = false; outcome = "not-root-port"; break;
        case 2: number.size = 3; outcome = "not-root-port"; break;
        case 3: pci.map = nullptr; outcome = "bar0-unavailable"; break;
        case 4: number.portNumber = 0; outcome = "port-out-of-range"; break;
        case 5: number.portNumber = 2; outcome = "port-out-of-range"; break;
        case 6: map.portsc() ^= 2u << 10; check = "failed"; outcome = "port-check-failed"; break;
        case 7: map.portsc() = 0xffffffff; check = "failed"; outcome = "port-check-failed"; break;
        case 8: map.portsc() = hs; check = "passed"; outcome = "already-off"; break;
        case 9: check = "passed"; outcome = "cleared"; break;
        case 10: port.rejectPolicy = true; check = "passed"; outcome = "cleared"; break;
        }
        const auto before = map.portsc();
        loader.disablePortConnectWake();
        assert(loader.strings.at("MTKBTPortWakeOutcome") == outcome);
        assert(loader.strings.at("MTKBTPortWakeCheck") == check);
        assert(lastLog.find(outcome) != std::string::npos);
        assert(lastLog.find(check) != std::string::npos);
        assert(loader.numbers.at("MTKBTPortWakePolicy") == (scenario != 0 && scenario != 10));
        assert(map.portsc() == (scenario >= 9 ? neutral : before));
        assert(pci.mapCalls == (scenario >= 3));
        assert(map.releases == (scenario >= 4));
        if (scenario >= 6) {
            assert(loader.numbers.at("MTKBTPortWakePort") == 1);
            assert(loader.numbers.at("MTKBTPortscBefore") == before);
            assert(loader.numbers.at("MTKBTPortscAfter") == map.portsc());
        } else {
            assert(!loader.numbers.count("MTKBTPortscBefore"));
            assert(!loader.numbers.count("MTKBTPortscAfter"));
        }
    }
    puts("PASS: port wake policy, root topology and speed rejection, unchanged PORTSC mask, readback and diagnostics");
}
'''
begin = header.index('    void disablePortConnectWake();')
end = header.index('    void powerOffController(', begin)
policy = next(line for line in loader.splitlines() if line.startswith('constexpr const char *kPortWakeSourcesPolicy'))
with tempfile.TemporaryDirectory(prefix='mtk-port-wake-') as tmp:
    project = Path(tmp)
    source = project / 'test.cpp'
    source.write_text(mock + header[begin:end] + '\n};\n' + policy + '\n' +
                      '\n'.join(function(name) for name in
                                ('disablePortConnectWake', 'clearPortWakeBits', 'reportPortWake')) + test)
    executable = project / 'verify'
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all', str(source), '-o', str(executable)], check=True)
    subprocess.run([str(executable)], check=True)
