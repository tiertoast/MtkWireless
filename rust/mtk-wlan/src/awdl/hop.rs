//! RA80N: same-band RX visits. No transport, clocks or locks here.
use mtk_common::{Error, Reader, Result, Writer};

pub const SIZE: usize = 76;
pub const RECOVER: u8 = 12;
pub const OUT: u8 = 13;
pub const BACK: u8 = 14;
pub const RETRY: u8 = 15;

pub fn center(home: u8, target: u8, mask: u8) -> u8 {
    if !(36..=165).contains(&home) || home == target {
        return 0;
    }
    match target {
        36 | 40 | 44 | 48 if mask & 15 == 15 => 42,
        149 | 153 | 157 | 161 if mask & 240 == 240 => 155,
        _ => 0,
    }
}

/// RA80Q. Firmware switch reasons (byte 5). 0 runs the full RF
/// calibration (DPD) on every switch: 82-480 ms on MT7922 (RA80P, ch 100).
/// mt76 uses 9 for off-channel visits; 4 is multi-channel concurrency.
pub const REASON_NORMAL: u8 = 0;
pub const REASON_MCC: u8 = 4;
pub const REASON_BYPASS_DPD: u8 = 9;

pub fn reason_ok(reason: u8) -> bool {
    matches!(reason, REASON_NORMAL | REASON_MCC | REASON_BYPASS_DPD)
}

pub fn request(
    buf: &mut [u8],
    primary: u8,
    width: u8,
    middle: u8,
    streams: u8,
    reason: u8,
) -> Result<()> {
    let delta = primary.abs_diff(middle);
    if !(36..=165).contains(&primary)
        || !(1..=2).contains(&streams)
        || !reason_ok(reason)
        || !matches!((width, delta), (0, 0) | (1, 2) | (2, 2 | 6))
    {
        return Err(Error::Invalid("5 GHz switch"));
    }
    let mut w = Writer::new(buf);
    w.put(&[primary, middle, width, streams, streams, reason])?;
    w.put(&[0; 4])?;
    w.u8(1)?;
    w.put(&[0; 6])?;
    w.put(&[width, middle])?;
    w.put(&[0; 57])
}

// Conservative EXT_CMD_RESULT contract. Require a matching sample on the
// ordinary BSS path before trying this firmware. No status inferred from seq.
pub fn reply(eid: u8, ext: u8, payload: &[u8]) -> Result<u8> {
    let mut r = Reader::new(payload);
    if eid != 0xed || ext != 0 || r.u8()? != 8 {
        return Err(Error::Invalid("channel response"));
    }
    r.skip(3)?;
    Ok(if r.le32()? == 0 { 1 } else { 2 })
}

/// RA80O. The HAL owns the radio lease. These are vetoes of the
/// optimisation only, in stable diagnostic order (one-based codes).
#[repr(C)]
#[derive(Default, Debug, Clone, Copy)]
pub struct Refusals {
    pub disabled: bool,
    pub uncalibrated: bool,
    pub off: bool,
    pub width: bool,
    pub block: bool,
    pub ns_pending: bool,
    pub infra_busy: bool,
    pub power: bool,
    pub system_power: bool,
    pub interface_down: bool,
    pub scan_request: bool,
    pub next_state: bool,
    pub state: bool,
    pub streams: bool,
    pub outbound: bool,
    pub inbound: bool,
    pub previous_skip: bool,
    pub pm_negative: bool,
    pub queue: bool,
}

pub const HOP: u8 = 0;
pub const ROC: u8 = 1;
pub const WAIT: u8 = 2;
pub const RESTED: u8 = 20;
pub const SETTLED: u8 = 21;

#[repr(C)]
#[derive(Debug, PartialEq, Eq)]
pub struct Decision {
    pub delay_us: u32,
    pub action: u8,
    pub reason: u8,
}

/// Rebase a future event once under the owner's lock. Do not refresh it
/// on ordinary retries. Zero means no event.
pub fn stamp(now: u64, event: u64) -> u64 {
    event.min(now)
}

fn remaining(now: u64, event: u64, budget: u64) -> u32 {
    if event == 0 {
        0
    } else {
        budget.saturating_sub(now.saturating_sub(event)) as u32
    }
}

pub fn admit(r: Refusals, now: u64, returned: u64, left: u64) -> Decision {
    let home = remaining(now, returned, 100_000);
    let guard = remaining(now, left, 3_000);
    let vetoes = [
        r.disabled,
        r.uncalibrated,
        r.off,
        r.width,
        r.block,
        r.ns_pending,
        r.infra_busy,
        r.power,
        r.system_power,
        r.interface_down,
        r.scan_request,
        r.next_state,
        r.state,
        r.streams,
        r.outbound,
        r.inbound,
        r.previous_skip,
        r.pm_negative,
        r.queue,
    ];
    let veto = vetoes.iter().position(|v| *v);
    // Rest applies to all visits. Settling after a firmware ROC protects
    // a direct switch only. A fallback retains the ordinary ROC semantics.
    if home != 0 || (guard != 0 && veto.is_none()) {
        let settling = veto.is_none() && guard > home;
        return Decision {
            delay_us: if settling { guard } else { home },
            action: WAIT,
            reason: if settling { SETTLED } else { RESTED },
        };
    }
    match veto {
        Some(i) => Decision {
            delay_us: 0,
            action: ROC,
            reason: i as u8 + 1,
        },
        None => Decision {
            delay_us: 0,
            action: HOP,
            reason: 0,
        },
    }
}

pub fn rested(now: u64, returned: u64) -> bool {
    remaining(now, returned, 100_000) == 0
}

/// Keep the same 3 ms post-ROC guard as SCC. The firmware does not
/// provide a separate RF position notification on an abort.
pub fn settled(now: u64, left: u64) -> bool {
    remaining(now, left, 3_000) == 0
}

#[repr(C)]
#[derive(Default, Debug)]
pub struct Clock {
    pub since: u64,
    pub dwell_ms: u32,
    pub phase: u8,
    pub budget_ms: u8,
}

/// RA80S. Longest direct visit. A data sequence has runs of six and five
/// 65.5 ms windows, and the grant arrives ~45 ms before the first one: 300 ms
/// covered four windows of each run (8 of 11), 450 ms covers both runs. It must
/// stay below ~495 ms, or a visit can reach the next run across idle slots.
pub const VISIT_MAX_MS: u32 = 450;

/// RA80U. On hardware (RA80T, 2026-12-22, AP on 100) 450 ms was slower than
/// 300 ms: 4.6 / 6.1 / 9.1 against 17.6 / 15.9 MB/s. Cause unknown.
pub const VISIT_DEFAULT_MS: u32 = 300;

/// Boot-arg value to limit. Out of range means the default.
pub fn visit_limit(ms: u32) -> u32 {
    if (100..=VISIT_MAX_MS).contains(&ms) {
        ms
    } else {
        VISIT_DEFAULT_MS
    }
}

pub const POLL: u8 = 0;
pub const OPEN: u8 = 1;
pub const CLOSE: u8 = 2;
pub const SKIP: u8 = 3;
pub const HOME: u8 = 4;
pub const UNCERTAIN: u8 = 5;

pub fn stale(now: u64, queued: u64) -> bool {
    now < queued || now.saturating_sub(queued) >= 25_000
}

/// Use the ordinary BSS command as a scale, not a guarantee of RF latency.
pub fn budget(cal_us: u64) -> u8 {
    cal_us.saturating_mul(4).div_ceil(1000).clamp(40, 200) as u8
}

/// RA80R. A strike turns the direct path off for a bounded cooldown:
/// 5, 10, 20, 40 s, then 60 s. Strikes reset after a clean visit.
pub fn cooldown_us(strikes: u32) -> u64 {
    let shift = strikes.clamp(1, 5) - 1;
    (5_000_000u64 << shift).min(60_000_000)
}

pub fn rearm(now: u64, off_at: u64, strikes: u32) -> bool {
    now >= off_at && now - off_at >= cooldown_us(strikes)
}

pub fn bucket(us: u64) -> u8 {
    [10_000, 20_000, 40_000, 80_000, 120_000, 200_000]
        .iter()
        .filter(|&&edge| us >= edge)
        .count() as u8
}

pub fn home_reply(seq: u8, status: u8) -> bool {
    status == 1 && matches!(seq, BACK | RETRY | RECOVER)
}

impl Clock {
    fn enter(&mut self, now: u64, phase: u8, action: u8) -> u8 {
        self.since = now;
        self.phase = phase;
        action
    }

    /// The caller serializes the inputs. 0 = pending, 1 = positive, 2 = failure.
    /// A canceled departure still needs an ordered return, even without a reply.
    pub fn step(&mut self, now: u64, cancel: bool, empty: bool, pm: u8, response: u8) -> u8 {
        let age = now.saturating_sub(self.since);
        let limit = if self.phase == RECOVER {
            200
        } else {
            self.budget_ms.clamp(40, 200)
        };
        let expired = age >= u64::from(limit) * 1000 || now < self.since;
        match self.phase {
            0 => {
                if cancel || pm > 1 || stale(now, self.since) || self.dwell_ms == 0 {
                    return SKIP;
                }
                if empty && pm == 1 {
                    self.dwell_ms = self.dwell_ms.min(VISIT_MAX_MS);
                    return self.enter(now, OUT, OUT);
                }
            }
            OUT => {
                // Consume an in-flight reply before returning, even on cancellation.
                if expired || response > 1 || (cancel && response == 1) {
                    return self.enter(now, BACK, BACK);
                }
                if response == 1 {
                    return self.enter(now, OPEN, OPEN);
                }
            }
            OPEN => {
                if cancel || now < self.since || age >= u64::from(self.dwell_ms) * 1000 {
                    return self.enter(now, CLOSE, CLOSE);
                }
            }
            CLOSE => {
                if empty || age >= 10_000 || now < self.since {
                    return self.enter(now, BACK, BACK);
                }
            }
            BACK | RETRY | RECOVER => {
                if response == 1 {
                    return HOME;
                }
                if expired || response > 1 {
                    if self.phase == RECOVER {
                        return UNCERTAIN;
                    }
                    if self.phase == RETRY {
                        return self.enter(now, RECOVER, RECOVER);
                    }
                    return self.enter(now, RETRY, RETRY);
                }
            }
            _ => return UNCERTAIN,
        }
        POLL
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn channels() {
        assert_eq!(center(100, 44, 15), 42);
        assert_eq!(center(36, 44, 15), 42);
        assert_eq!(center(44, 44, 255), 0);
        assert_eq!(center(6, 44, 255), 0);
        assert_eq!(center(100, 149, 240), 155);
        for ch in 0..=255 {
            assert_eq!(center(100, ch, 0b11101110), 0);
        }
        assert_eq!(center(100, 52, 255), 0);
    }

    #[test]
    fn wire() {
        let mut b = [0xff; SIZE];
        request(&mut b, 44, 2, 42, 2, REASON_NORMAL).unwrap();
        assert_eq!(
            &b[..19],
            &[44, 42, 2, 2, 2, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 2, 42]
        );
        assert!(b[19..].iter().all(|v| *v == 0));
        request(&mut b, 44, 2, 42, 2, REASON_BYPASS_DPD).unwrap();
        assert_eq!(
            &b[..19],
            &[44, 42, 2, 2, 2, 9, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 2, 42]
        );
        request(&mut b, 100, 2, 106, 2, REASON_MCC).unwrap();
        assert_eq!(b[5], 4);
        for n in 0..SIZE {
            assert!(request(&mut b[..n], 100, 2, 106, 2, 0).is_err());
        }
        assert!(request(&mut b, 100, 2, 42, 2, 0).is_err());
        assert!(request(&mut b, 100, 2, 106, 0, 0).is_err());
        for r in 0..=255u8 {
            assert_eq!(
                request(&mut b, 44, 2, 42, 2, r).is_ok(),
                matches!(r, 0 | 4 | 9)
            );
        }
    }

    #[test]
    fn replies() {
        let mut b = [8, 0, 0, 0, 0, 0, 0, 0];
        for n in 0..8 {
            assert!(reply(237, 0, &b[..n]).is_err());
        }
        assert_eq!(reply(237, 0, &b), Ok(1));
        assert!(reply(1, 0, &b).is_err());
        assert!(reply(237, 1, &b).is_err());
        b[7] = 1;
        assert_eq!(reply(237, 0, &b), Ok(2));
        b[0] = 7;
        assert!(reply(237, 0, &b).is_err());
    }

    fn clock() -> Clock {
        Clock {
            since: 1,
            dwell_ms: 999,
            phase: 0,
            budget_ms: 0,
        }
    }

    #[test]
    fn gate_and_cap() {
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 0, 0), POLL);
        assert_eq!(c.step(3, false, false, 1, 0), POLL);
        assert_eq!(c.step(4, false, true, 1, 0), OUT);
        assert_eq!(c.step(10, false, true, 1, 1), OPEN);
        assert_eq!(c.dwell_ms, 450);
        assert_eq!(c.step(450009, false, true, 1, 0), POLL);
        assert_eq!(c.step(450010, false, false, 1, 0), CLOSE);
        assert_eq!(c.step(460009, false, false, 1, 0), POLL);
        assert_eq!(c.step(460010, false, false, 1, 0), BACK);
        assert_eq!(c.step(460011, false, true, 1, 1), HOME);
        assert!(!rested(560010, 460011));
        assert!(rested(560011, 460011));
        assert!(!rested(0, u64::MAX));
    }

    #[test]
    fn missing_and_late() {
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(40002, false, true, 1, 1), BACK);
        assert_eq!(c.step(80002, false, true, 1, 0), RETRY);
        assert_eq!(c.step(120002, false, true, 1, 1), HOME);
    }

    #[test]
    fn preemption() {
        assert!(stale(1, 2));
        assert!(stale(25_005, 5));
        assert!(!stale(25_004, 5));
        assert!(!settled(3099, 100));
        assert!(settled(3100, 100));
        assert!(!settled(0, 100));
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(3, true, true, 1, 0), POLL);
        assert_eq!(c.step(40002, true, true, 1, 0), BACK);
        assert_eq!(c.step(40003, true, true, 1, 1), HOME);
    }

    #[test]
    fn revoke() {
        assert_eq!(clock().step(2, true, true, 1, 0), SKIP);
        assert_eq!(clock().step(2, false, true, 2, 0), SKIP);
        assert_eq!(clock().step(25001, false, true, 0, 0), SKIP);
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(3, true, true, 1, 1), BACK);
        assert_eq!(c.step(4, true, true, 1, 2), RETRY);
        assert_eq!(c.step(5, true, true, 1, 1), HOME);
        let mut c = clock();
        c.phase = OPEN;
        assert_eq!(c.step(2, true, false, 1, 0), CLOSE);
        assert_eq!(c.step(3, true, true, 1, 0), BACK);
    }
}

#[cfg(test)]
mod admission_tests {
    use super::*;

    #[test]
    fn every_veto_set_makes_progress() {
        let now = 200_000;
        for bits in 0..(1u32 << 19) {
            let r = Refusals {
                disabled: bits & (1 << 0) != 0,
                uncalibrated: bits & (1 << 1) != 0,
                off: bits & (1 << 2) != 0,
                width: bits & (1 << 3) != 0,
                block: bits & (1 << 4) != 0,
                ns_pending: bits & (1 << 5) != 0,
                infra_busy: bits & (1 << 6) != 0,
                power: bits & (1 << 7) != 0,
                system_power: bits & (1 << 8) != 0,
                interface_down: bits & (1 << 9) != 0,
                scan_request: bits & (1 << 10) != 0,
                next_state: bits & (1 << 11) != 0,
                state: bits & (1 << 12) != 0,
                streams: bits & (1 << 13) != 0,
                outbound: bits & (1 << 14) != 0,
                inbound: bits & (1 << 15) != 0,
                previous_skip: bits & (1 << 16) != 0,
                pm_negative: bits & (1 << 17) != 0,
                queue: bits & (1 << 18) != 0,
            };
            let expected = if bits == 0 { HOP } else { ROC };
            for (returned, left) in [(0, 0), (now, 0), (0, now), (now, now), (now - 99_999, now)] {
                let d = admit(r, now, returned, left);
                let due = now + u64::from(d.delay_us);
                if d.action == WAIT {
                    assert!((1..=100_000).contains(&d.delay_us));
                    assert!(matches!(d.reason, RESTED | SETTLED));
                    assert_eq!(admit(r, due - 1, returned, left).delay_us, 1);
                } else {
                    assert_eq!(d.delay_us, 0);
                }
                let done = admit(r, due, returned, left);
                assert_eq!(done.action, expected);
                assert_eq!(
                    done.reason,
                    if bits == 0 {
                        0
                    } else {
                        bits.trailing_zeros() as u8 + 1
                    }
                );
                assert_eq!(done.delay_us, 0);
            }
        }
    }

    #[test]
    fn retry_does_not_restart_the_budget() {
        let mut event = u64::MAX;
        for delta in 0..=100_000 {
            let now = 42 + delta;
            event = stamp(now, event);
            assert_eq!(event, 42);
            let d = admit(Refusals::default(), now, event, event);
            assert_eq!(d.delay_us as u64, 100_000 - delta);
            assert_eq!(rested(now, event), delta == 100_000);
            assert_eq!(settled(now, event), delta >= 3_000);
        }
    }
}

#[cfg(test)]
mod recovery_tests {
    use super::*;

    #[test]
    fn bounded_recovery() {
        assert_eq!(budget(1), 40);
        assert_eq!(budget(20_001), 81);
        assert_eq!(budget(u64::MAX), 200);
        assert_eq!(bucket(40_000), 3);
        for seq in 0..=255 {
            for result in 0..=2 {
                assert_eq!(
                    home_reply(seq, result),
                    result == 1 && matches!(seq, 12 | 14 | 15)
                );
            }
        }
        // Every combination of lost, negative and positive replies,
        // sampled on both sides of each deadline. Never infer home from time.
        for ms in 40..=200 {
            for mut pattern in 0..625 {
                let mut c = Clock {
                    phase: OUT,
                    budget_ms: ms,
                    dwell_ms: 300,
                    ..Default::default()
                };
                let mut now = 0;
                let mut confirmed = false;
                let mut finished = false;
                for _ in 0..4 {
                    let before = c.phase;
                    let limit = if before == RECOVER { 200 } else { ms as u64 };
                    let event = pattern % 5;
                    pattern /= 5;
                    let status = [0, 1, 2, 1, 2][event];
                    now += limit * 1000 - u64::from(event == 1 || event == 2);
                    confirmed |= home_reply(before, status);
                    let action = c.step(now, true, true, 1, status);
                    if action == HOME || action == UNCERTAIN {
                        assert_eq!(action == HOME, confirmed);
                        assert!(now <= 800_000);
                        finished = true;
                        break;
                    }
                    assert!(matches!(action, BACK | RETRY | RECOVER));
                }
                assert!(finished);
            }
        }
    }
}

#[cfg(test)]
mod cooldown_tests {
    use super::*;

    #[test]
    fn bounded_cooldown() {
        assert_eq!(cooldown_us(0), 5_000_000);
        assert_eq!(cooldown_us(1), 5_000_000);
        assert_eq!(cooldown_us(2), 10_000_000);
        assert_eq!(cooldown_us(4), 40_000_000);
        assert_eq!(cooldown_us(5), 60_000_000);
        assert_eq!(cooldown_us(u32::MAX), 60_000_000);
        for strikes in 0..10 {
            let wait = cooldown_us(strikes);
            assert!(wait <= 60_000_000);
            assert!(!rearm(1_000 + wait - 1, 1_000, strikes));
            assert!(rearm(1_000 + wait, 1_000, strikes));
            // A clock that goes backwards never rearms early.
            assert!(!rearm(999, 1_000, strikes));
        }
    }
}

#[cfg(test)]
mod visit_tests {
    use super::*;
    use crate::awdl::protocol::{AW_US, Reservation};
    use crate::awdl::timeline::{Window, grant_covers_window};

    /// Windows of a run starting at `first` that one visit covers.
    fn covered(limit: u32, grant_at: u64, first: u64, count: u64) -> u64 {
        let eaw = 4 * u64::from(AW_US);
        let mut g = Reservation::default();
        g.request(1, 44, grant_at - 10_000);
        assert!(g.grant(1, 44, limit, grant_at));
        (0..count)
            .filter(|i| {
                let start = first + i * eaw;
                let w = Window {
                    start,
                    end: start + eaw,
                    channel: 44,
                    presence: 4,
                    ..Default::default()
                };
                grant_covers_window(&w, &g, start)
            })
            .count() as u64
    }

    #[test]
    fn limits() {
        for ms in [0, 1, 99, 451, 1100, u32::MAX] {
            assert_eq!(visit_limit(ms), 300);
        }
        for ms in [100, 300, 449, 450] {
            assert_eq!(visit_limit(ms), ms);
        }
    }

    #[test]
    fn whole_data_run() {
        let first = 1_000_000;
        // RA80R: four windows whatever the run length.
        assert_eq!(covered(300, first - 45_000, first, 6), 4);
        for early in (34_000..=45_000).step_by(1000) {
            assert_eq!(covered(450, first - early, first, 6), 6);
            assert_eq!(covered(450, first - early, first, 5), 5);
        }
    }

    #[test]
    fn never_reaches_the_next_run() {
        // Seven slots from one run's start to the next in idle sequences,
        // for grants up to 19 ms late (9 ms start tolerance, 10 ms switch).
        let first = 1_000_000;
        let next = first + 7 * 4 * u64::from(AW_US);
        for grant_at in (first - 45_000..=first + 19_000).step_by(1000) {
            assert_eq!(covered(VISIT_MAX_MS, grant_at, next, 1), 0);
        }
    }
}
