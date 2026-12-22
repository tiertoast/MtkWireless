#!/usr/bin/env python3
"""Targeted source guard for RA80N and RA80O. This is not a general C++ verifier."""
from pathlib import Path
import re
import sys

root = Path(__file__).resolve().parents[1]
src = Path(sys.argv[1]) if len(sys.argv)>1 else root / "kext/Wifi/vendor/SimpleMtkWlan/hal_mwx/MtkMwx.cpp"
code = re.sub(r'//[^\n]*|/\*.*?\*/', '', src.read_text(), flags=re.S)
errors = []
wait = r'(?:tsleep_nsec|mwxSleepNsec|mwx_mcu_(?:send_wait|send_mbuf_wait|sleep_resp|wait_resp_\w+)|mt7921_mcu_set_chan_info|commandSleep|IOSleep|msleep|mwx_reset)'
danger = re.compile(r'\b(?:'+wait+r'|mwx_awdl_current|operation\.valid|mwx_hop_send|mwx_mcu_send_mbuf|mwx_dma_tx_enqueue)\s*\(')

def body(name):
    match = re.search(r'\b'+re.escape(name)+r'\s*\([^;{}]*\)\s*\{',code)
    if not match:
        raise SystemExit("missing function " + name)
    start = match.end()
    level = 1
    for i in range(start,len(code)):
        level += (code[i]=='{') - (code[i]=='}')
        if not level:
            return code[start:i]
    raise SystemExit("unclosed function " + name)

def check(name):
    text = body(name)
    # Track lexical branches separately. At branch exit resume the outer
    # lock set (early unlock + return does not unlock the continuing path).
    stack = []
    held = set()
    for m in re.finditer(r'[{}]|IOLock(?:Unl|L)ock\(([^)]+)\)|'+danger.pattern,text):
        op = m[0]
        if op == '{':
            stack.append(held.copy())
        elif op == '}':
            held = stack.pop()
        elif op.startswith('IOLockLock'):
            if m[1] in held:
                errors.append(name + " recursive " + m[1])
            held.add(m[1])
        elif op.startswith('IOLockUnlock'):
            held.discard(m[1])
        elif held or name.endswith('_locked'):
            errors.append(f"{name} {op} under {held}")
    if name.startswith('mwx_hop_'):
        if name=='mwx_hop_worker':
            text = text.replace('IOSleep(1);','')
        if re.search(r'\b'+wait+r'\s*\(',text):
            errors.append(name + " unexpected wait/reset")

for fn in ['awdlReserve','awdlInfraWakeIfIdle','mwx_awdl_quiesce','mwx_awdl_abort',
           'mwx_mcu_rx_event','mwx_txwi_get','mwx_mac_tx_free','mwx_rx']:
    check(fn)
if errors:
    raise SystemExit('\n'.join(errors))
reserve=body('awdlReserve')
if 'ic_wcl_join_requested' in body('mwx_hop_ready_locked') or 'return mwx_hop_dispatch' in reserve:
    errors.append('persistent join request or missing same-call fallback')
if 'MTK_ROUTE_ROC' not in reserve or 'mtk_wlan_hop_admit' not in body('mwx_hop_dispatch'):
    errors.append('missing Rust admission or ROC route')
if errors:
    raise SystemExit('\n'.join(errors))
for fn in ['mwx_home_watch','mwx_home_confirm_locked','mwx_hop_observe_locked','awdlInfraSleep','mwx_hop_refused_locked','mwx_hop_hold_locked',
           'mwx_hop_advertised','mwx_hop_owner_locked','mwx_hop_inputs_locked','mwx_hop_worker','mwx_hop_center','mwx_hop_ready_locked','mwx_hop_dispatch',
           'mwx_hop_send','mwx_dma_tx_enqueue','mwx_dma_tx_enqueue_locked','mwx_mcu_alloc_msg']:
    check(fn)
if 'ic_wcl_join_requested' in body('mwx_hop_inputs_locked') + body('mwx_hop_owner_locked'):
    errors.append('WCL join intent is not a transition')
dispatch=body('mwx_hop_dispatch')
if not 0 <= dispatch.find('task_add(') < dispatch.find('h.active=true'):
    errors.append('intent published before successful enqueue')
ring = body('mwx_mcu_send_mbuf')
prefix = ring.split('if(directSeq)')[0]
fast = re.search(r'if\(directSeq\)\s*\{([^{}]*)\}',ring)
if not fast or 'return rv;' not in fast[1] or re.search(wait+r'\s*\(',prefix+fast[1]):
    errors.append('lost direct queue fast path')
if 'NULL,seq)' not in body('mwx_hop_send') or 'sc_mcu_seq>=MTK_HOP_RECOVER' not in body('mwx_mcu_claim_seq'):
    errors.append('lost sequence isolation')
if 'rxd_seq>=MTK_HOP_RECOVER' not in body('mwx_mcu_rx_event') or 'MTK_HOP_RECOVER' not in body('mwx_hop_worker'):
    errors.append('missing recovery isolation')
for fn in ['mwx_hop_tx_held','mwx_hop_tx_hold']:
    check(fn)
start=body('mwx_start')
if not 0 <= start.find('mwx_hop_tx_hold(') < start.find('mq_dequeue(') < start.find('ifq_dequeue('):
    errors.append('home output dequeued before the visit check')
if body('mwx_home_watch').count('mwx_tx_resume(sc)')!=2 or 'mwx_tx_resume(sc)' not in body('mwx_dma_timeo'):
    errors.append('missing resume after a visit')
if errors:
    raise SystemExit('\n'.join(errors))
print("RA80P recovery, admission, lock and wait checks PASS")
