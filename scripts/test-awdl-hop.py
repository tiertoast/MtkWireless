#!/usr/bin/env python3
"""Exercise the actual HAL worker and Rust ABI with a simulated clock and radio."""
from pathlib import Path
import tempfile
import subprocess

root = Path(__file__).resolve().parents[1]
src = (root/'kext/Wifi/vendor/SimpleMtkWlan/hal_mwx/MtkMwx.cpp').read_text()
def extract(start,end):
    a=src.index(start)
    return src[a:src.index(end,a)]

fields=extract('    struct task sc_hop_task;', '    MtkMwx::AwdlRocTiming sc_awdl_roc_timing;')
worker=extract('static void mwx_hop_worker(void *arg)', 'uint8_t MtkMwx::awdlVht80Channels(')
program=r'''
#include <cassert>
#include <cstdio>
#include "mtk_wlan.h"
#include <AWDL/AwdlProtocol.hpp>
struct task {};
struct mwx_softc {
    int sc_awdl_lock=2;
    bool sc_resetting=false,sc_detaching=false,sc_sys_suspended=false;
    uint64_t sc_awdl_native_session=1,sc_awdl_scc_roc_left_at=0;
    struct { unsigned mt_inuse; } sc_txwi;
    mtkawdl::Reservation sc_awdl_roc;
    struct { uint64_t session, grantAtUS; uint8_t token,channel; } sc_awdl_roc_timing;
    struct { bool band2g,wide; } sc_awdl_tx_status;
    struct { struct { struct { int *ni_chan; } ni; } vif_mn; } sc_awdl_vif;
    struct { int ic_channels[166]; } sc_ic;
''' + fields + r'''
};
int held, mwx_txq_lock=1, scenario;
unsigned sends;
uint64_t stamp;
mwx_softc *device;
void IOLockLock(int lock) { assert(!held); held=lock; }
void IOLockUnlock(int lock) { assert(held==lock); held=0; }
uint64_t mwx_awdl_now() { return stamp; }
bool mwx_hop_ready_locked(mwx_softc *,uint32_t) { assert(held==2); return true; }
void IOSleep(int ms) {
    assert(!held && ms==1 && stamp<500000);
    stamp+=1000;
    auto &h=device->sc_hop;
    if(scenario==5) h.cancel=true;
    if(scenario==6) device->sc_resetting=true;
    if(scenario==7) device->sc_awdl_native_session=0;
    if(scenario==9 && stamp>5000) device->sc_txwi.mt_inuse=0;
    if(h.txChannel) assert(device->sc_awdl_roc.granted && h.txChannel==44);
}
int mwx_hop_send(mwx_softc *sc,uint8_t seq) {
    assert(!held && !sc->sc_awdl_roc.granted && !sc->sc_hop.txChannel);
    assert(seq==13+sends && sends<3);
    ++sends;
    auto &h=sc->sc_hop;
    if(scenario==1 && seq==13) return 1;
    if(scenario==2 && seq==13) return 0;
    if(scenario==3 && seq!=13) return 0;
    if(scenario==4 && seq==14) return 1;
    if(scenario==8 && seq==13) h.cancel=true;
    h.received=stamp+5;
    stamp+=5;
    h.response=1;
    return 0;
}
''' + worker + r'''
int main() {
    for(scenario=0; scenario<12; ++scenario) {
        mwx_softc sc={};
        auto &h=sc.sc_hop;
        h.active=true;
        h.pm=scenario==10 ? 2 : 1;
        h.clock={1,20,0};
        sc.sc_awdl_roc_timing={1,0,9,44};
        sc.sc_awdl_roc.request(9,44,1);
        sc.sc_txwi.mt_inuse=scenario==9 || scenario==11;
        device=&sc; stamp=1; sends=0;
        mwx_hop_worker(&sc);
        auto &d=h.stats;
        assert(!held && !h.active && !h.txChannel && !h.expected);
        assert(!sc.sc_awdl_roc.pending && !sc.sc_awdl_roc.granted);
        switch(scenario) {
        case 0: case 9: assert(d.out && d.back && !h.off && sends==2 && stamp>=20000); break;
        case 1: case 2: assert(!d.out && d.failed && h.off && d.back && sends==2); break;
        case 3: assert(d.out && !d.back && d.backFailed==2 && h.uncertain && sends==3); break;
        case 4: assert(d.backFailed==1 && d.back && h.off && !h.uncertain && sends==3); break;
        case 5: case 7: assert(d.canceled && d.out && d.back && stamp<20000); break;
        case 6: assert(h.uncertain && !d.back && sends==1); break;
        case 8: assert(!d.out && d.canceled && d.back && sends==2); break;
        case 10: case 11: assert(d.skipped && !sends && !h.uncertain); break;
        }
    }
    puts("12 simulated RA80N worker cases PASS");
}
'''
lib=root/'build/rust-host'
subprocess.run(['cargo','build','-q','-p','mtk-ffi','--features','wifi','--target-dir',lib],
               cwd=root/'rust',check=True)
with tempfile.TemporaryDirectory() as work:
    cpp=Path(work)/'hop.cpp'
    cpp.write_text(program)
    exe=cpp.with_suffix('')
    subprocess.run(['clang++','-std=c++14','-Wall','-Wextra','-fsanitize=address,undefined',
                    '-Ikext/include','-Ikext/Wifi','-Ikext/Wifi/vendor/include',
                    cpp,lib/'debug/libmtk_ffi.a','-o',exe],cwd=root,check=True)
    subprocess.run([exe],check=True)
