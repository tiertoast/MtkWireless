# AirDrop on MT7922: status (2026-12-23)

Work done in this fork on AirDrop speed, iPhone to Mac. Goal: MacBook-like
speed (about 75 MB/s) with the access point (AP) on automatic channel.

**Result:** with the AP fixed on channel 44, 57-72 MB/s. With the AP on
another channel (100 or 108), 6-33 MB/s and very variable.
**Recommendation:** fix the AP on channel 44.

## Test machine

A Hackintosh, not a real Mac Pro: AMD Ryzen 7 9800X3D, SMBIOS MacPro7,1,
OpenCore 1.0.9, MT7922 (`14c3:0616`), Ethernet connected as well as Wi-Fi.
Sender: iPhone 17 Pro, no cable. Files of about 1.15 GB.

macOS is now 26.7.5 (25G450). **Only RA80V ran on 26.7.5.** Every other
result below is from an earlier macOS 26.7 build, so channel 44 has not been
measured on 26.7.5 yet.

## Where the code is

| Branch | Content |
|---|---|
| `main` | RA80J, the stable build, released as `v1.1.3-ra80j` |
| `feat/awdl-hop-n` | RA80L to RA80V, **experimental**: direct channel hop and diagnostics. No release |

On channel 44 the experimental branch has no clear advantage over `main`.

## Measurements

| Build | Change | AP channel | MB/s |
|---|---|---|---|
| RA80I | before the fix | 44 | 1-41 |
| **RA80J** | advertises 44 in idle AWDL slots | 44 | **57-64** |
| RA80J | same build | 100 | 0.2-0.5 |
| RA80K | off-channel visits as JOIN (not kept) | 100 | no effect |
| RA80L | longer firmware visits, 20 MHz | 100 | 8.6 (two slower sends canceled) |
| RA80M | first direct hop at 80 MHz (not kept) | 100 | macOS hung: deadlock |
| RA80N-P | locking, fallback and recovery fixes | 100 | hop not usable yet |
| RA80Q | hop without DPD recalibration | 100 | hop in about 10 ms, then turned itself off |
| RA80R | hop retries after a cooldown | 100 | 20 / 25 / 17 |
| RA80S | visits up to 450 ms | 100 | 6 / 6 / 17 |
| RA80T | home traffic waits instead of being dropped | 100 | 5-9 at 450 ms, 11-33 at 300 ms |
| **RA80T** | same build | 44 | **64 / 60 / 72** |
| RA80U | scans kept away from transfers | 44 | 38 / 60 / 72 |
| RA80U | same build | 108 | 7 / 30 / 6 |
| RA80V | diagnosis only | 108 | 8.5 (one send) |

Reference, a real MacBook (M4 Pro): about 75 MB/s with the AP on 100.

## What we know

- On channel 44, AWDL and the AP share one channel, so the radio never has to
  leave. That is what makes it fast.
- Off channel 44, a direct hop with switch reason 9 (bypass DPD) out and 0
  back takes about 10 ms. Reason 0 both ways took 82-480 ms.
- The hop alone is not enough. In the RA80V send, speed sat at either about 6
  or about 24 MB/s, with the same number of hops and the same time on 44.
- In the slow stretches of that send the iPhone sent about 4 times fewer
  frames, almost all still at the top PHY rate (HE80 MCS 11).
- Probable, not proven: the iPhone slows down because replies arrive late
  while our radio is on the AP's channel.
- Ruled out as the main cause: lost frames, driver drops, a full UDP receive
  buffer, the QUIC window (off channel 44), our own deferred transmissions,
  ROC fallbacks.
- Speed varies a lot between identical sends. Compare at least three.

## Open problems

1. **Wi-Fi stays at 20 MHz until reboot after one stalled join.** After a join
   that stalls before EAPOL, `joinCompatLevel` (`WCL.cpp`) is remembered for
   that network and never cleared. Seen once; possible on any channel, and
   `main` has the same code. Workaround: reboot.
2. **The first hop after each join fails** after about 470 ms. 3 of 3 joins
   on channel 108. Experimental branch only.
3. **Wi-Fi dropped once** with "missed beacons timeout" while hopping.
   Probable cause: the time spent on 44. Experimental branch only.
4. **The first send after a reboot** can be slow or not start. Turning AirDrop
   off and on usually helps. Cause unknown.

The first three were first seen on RA80V, on macOS 26.7.5, booting with the
AP already on 108. Whether 26.7.5 plays a part is not known.

## Next steps

1. Three sends with the AP on 44 under macOS 26.7.5.
2. Fix problem 1.

## Boot-args (experimental branch)

| Boot-arg | Effect |
|---|---|
| `amtk_awdl_hop=0` | turns the direct hop off |
| `amtk_awdl_hop_visit=<ms>` | longest visit, 100-450, default 300 |
| `amtk_awdl_hop_hold=0` | does not queue home traffic during a visit |
| `amtk_awdl_scan_defer=<s>` | one scan per `<s>` during transfers, 10-600, 0 off, default 120 |
| `amtk_awdl_offchan_dwell=0` | turns the longer firmware visits off |
