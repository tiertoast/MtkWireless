#ifndef MtkWirelessBT_HidSdp25G332_hpp
#define MtkWirelessBT_HidSdp25G332_hpp

#include <stdint.h>

namespace HidSdp25G332 {

constexpr uint64_t fileOffset = 0x244000;
constexpr uint32_t requestOffset = 0xfac;

// Normal SDP client connect branch. The separate native 1024-byte mode is
// still selected by its original flag. The replacement initializes the two
// limits and uses the common L2CAP configuration path at RVA 0x240f7d.
constexpr uint8_t originalRequest[] {
    0x44, 0x0f, 0xb7, 0x60, 0x58,
    0x41, 0xc7, 0x85, 0xd0, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
};

constexpr uint8_t replacementRequest[] {
    0x66, 0xc7, 0x40, 0x58, 0x20, 0x02, // movw $544, 0x58(%rax): attribute limit
    0x66, 0x41, 0xbc, 0x40, 0x02,       // movw $576, %r12w: L2CAP receive MTU
    0xeb, 0xc4,                         // jmp 0x240f7d
    0x90, 0x90, 0x90,
};

static_assert(sizeof(originalRequest) == sizeof(replacementRequest));

} // namespace HidSdp25G332

#endif
