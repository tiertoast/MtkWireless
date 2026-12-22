#!/usr/bin/env python3
"""RA80T: home output stays queued during a visit, is never lost or stuck."""
from pathlib import Path
import subprocess
import tempfile

root=Path(__file__).resolve().parents[1]
src=(root/'kext/Wifi/vendor/SimpleMtkWlan/hal_mwx/MtkMwx.cpp').read_text()
def extract(start,end):
    a=src.index(start)
    return src[a:src.index(end,a)]
hold=extract('static bool mwx_hop_tx_held(struct mwx_softc *sc)\n{','static int\nmwx_dma_tx_enqueue_locked(')
program=r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#define __PRIVATE_SPI__ 1
struct Iface { int signals; void signalOutputThread() { ++signals; } };
struct ifq { int oactive; unsigned queued; };
struct mwx_softc;
struct ifnet { ifq if_snd; void (*if_start)(ifnet *); Iface *iface; mwx_softc *sc; };
struct mwx_softc {
    int sc_awdl_lock=2;
    struct { ifnet ic_if; } sc_ic;
    struct {
        bool enabled=true, txHold=true, active, uncertain;
        uint64_t txHeldAt;
        struct { uint64_t txHolds, txHeldMaxUS; } stats;
    } sc_hop;
    bool full;
    unsigned sent, lost;
} *dev;
int held, unlocks, endAt, beginAt;
uint64_t stamp=1000;
void mwx_tx_resume(mwx_softc *);
void visitEnds() { dev->sc_hop.active=false; mwx_tx_resume(dev); }
void IOLockLock(int l) { assert(!held); held=l; }
// Another thread may end or begin a visit between any two critical sections.
void IOLockUnlock(int l) {
    assert(held==l); held=0;
    const int n=++unlocks;
    if(n==endAt) visitEnds();
    if(n==beginAt) dev->sc_hop.active=true;
}
uint64_t mwx_awdl_now() { return stamp; }
bool mwx_tx_full(mwx_softc *sc) { return sc->full; }
int ifq_is_oactive(ifq *q) { return q->oactive; }
void ifq_set_oactive(ifq *q) { q->oactive=1; }
void ifq_clr_oactive(ifq *q) { q->oactive=0; }
"""+hold+r"""
// Same order as mwx_start: full, visit, dequeue.
void start(ifnet *ifp) {
    auto *sc=ifp->sc;
    if(ifq_is_oactive(&ifp->if_snd)) return;
    for(;;) {
        if(mwx_tx_full(sc)) { ifq_set_oactive(&ifp->if_snd); break; }
        if(mwx_hop_tx_hold(sc,ifp)) break;
        if(!ifp->if_snd.queued) break;
        --ifp->if_snd.queued;
        if(sc->sc_hop.active) ++sc->lost; else ++sc->sent;
    }
}
int main() {
    Iface iface={};
    auto setup=[&](mwx_softc &s) {
        s={}; dev=&s; iface.signals=0; unlocks=endAt=beginAt=0; stamp=1000;
        s.sc_ic.ic_if={{0,20},start,&iface,&s};
    };
    mwx_softc s;
    auto &q=s.sc_ic.ic_if.if_snd;
    // A visit keeps everything; other resume sources do not break it.
    setup(s); s.sc_hop.active=true;
    start(&s.sc_ic.ic_if);
    for(int i=0;i<5;++i) { stamp+=80000; mwx_tx_resume(&s); start(&s.sc_ic.ic_if); }
    assert(q.oactive && q.queued==20 && !s.sent && !s.lost && !iface.signals);
    visitEnds();
    assert(!q.oactive && !q.queued && s.sent==20 && !s.lost && iface.signals==1);
    assert(s.sc_hop.stats.txHolds==1 && s.sc_hop.stats.txHeldMaxUS==400000 && !s.sc_hop.txHeldAt);
    // Next visit counts again.
    s.sc_hop.active=true; q.queued=3; start(&s.sc_ic.ic_if); visitEnds();
    assert(s.sc_hop.stats.txHolds==2 && s.sent==23);
    // Lost wakeup: end the visit at every possible interleaving.
    for(int at=1;at<=12;++at) {
        setup(s); s.sc_hop.active=true; endAt=at;
        start(&s.sc_ic.ic_if);
        if(unlocks<at) visitEnds();
        assert(!q.oactive && !q.queued && s.sent==20 && !s.lost && !held);
        assert(!s.sc_hop.txHeldAt);
    }
    // A visit that begins while output runs: at most the frame in hand.
    for(int at=1;at<=20;++at) {
        setup(s); beginAt=at;
        start(&s.sc_ic.ic_if);
        assert(s.lost<=1 && s.sent+s.lost+q.queued==20 && q.oactive);
        visitEnds();
        assert(!q.oactive && s.sent+s.lost==20);
    }
    // A full ring still holds after the visit, until its own resume.
    setup(s); s.sc_hop.active=true; start(&s.sc_ic.ic_if);
    s.full=true; visitEnds(); assert(q.oactive && q.queued==20);
    s.full=false; mwx_tx_resume(&s); assert(!q.oactive && s.sent==20);
    // Uncertain channel, boot-arg off and hop disabled: previous rule.
    for(int k=0;k<3;++k) {
        setup(s); s.sc_hop.active=true;
        if(k==0) s.sc_hop.uncertain=true;
        if(k==1) s.sc_hop.txHold=false;
        if(k==2) s.sc_hop.enabled=false;
        start(&s.sc_ic.ic_if);
        assert(!q.oactive && s.lost==20 && !s.sc_hop.stats.txHolds);
    }
    puts("RA80T home output hold, interleavings and resume PASS");
}
"""
with tempfile.TemporaryDirectory() as work:
    cpp=Path(work)/'hold.cpp'
    cpp.write_text(program)
    exe=cpp.with_suffix('')
    subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Wno-missing-field-initializers',
                    '-fsanitize=address,undefined',cpp,'-o',exe],check=True)
    subprocess.run([exe],check=True)
