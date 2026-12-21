"""Cycle-accurate model of the pulse table logic that
model_composer/build_pulse_generator.m builds (one output), with tests against
the ideal output.

Run it after changing the logic or its timing (LMAX, K, DL) in either file:

    python tools/pulse_table_model.py

How the logic works. Each output has a table of pulses in two BRAMs (start and
last tick of each pulse, sorted, ended by the marker 0xFFFFFFFF) and a ring of
K registers between the BRAMs and one comparator:

- The reader walks through the table, wrapping to entry 0 after the last pulse
  (register 'last'), and reads one entry per clock while the ring has room. A
  clock without a read puts the last address on the BRAM, which always holds
  the end marker, so every entry coming out of the BRAM is a real one: the
  logic needs no knowledge of the BRAM's read latency, as long as it is at
  most LMAX clocks.
- The head register holds the pulse being played. When the compare counter
  leaves the head's last tick, the next entry moves from the ring into the
  head on the next clock, so pulses may be 1 tick long and 1 tick apart.
- After the last pulse of a period the head is already the first pulse of
  the next period; it ends no later than the last one did, so it can neither
  fire nor end before the counter wraps to 0. No other bookkeeping is needed.
- A counter reset (register 'reset') empties the ring and restarts the reader
  at entry 0. The compare counter lags the counter by DL clocks, enough for
  the ring to refill before the first tick of the new period reaches it.

So any table works: the Python side only joins overlapping or touching pulses,
drops pulses that start at or after the period end and cuts the last one at
the period end, and writes the tables only while the generator is stopped,
followed by a counter reset. The period is at least MIN_PERIOD ticks, which
the top-level counter needs to wrap.

Every test runs for BRAM read latencies of 1..LMAX clocks.
"""
import random
import sys

END = 0xFFFFFFFF   # end marker: fills a table after its last pulse

# Timing of the built design (model_composer/build_pulse_generator.m)
LMAX = 6         # largest BRAM read latency the logic allows
K = 8            # ring registers per output (a power of 2; 6 is the least that works)
DL = 2 * LMAX + 7  # the compare counter lags the counter by DL clocks (2 * LMAX + 3 is the least)
MIN_PERIOD = 4   # the top-level counter wraps only for periods of 4 ticks or more


class Output:
    """One out_<k> subsystem, clock by clock. Names follow the Simulink blocks.

    mem: the BRAM contents, [(start, last), ...] of 2**aw entries; last: the
    register 'last' (index of the last pulse; 0 for an empty table). step(c,
    rst) takes the counter and the reset pulse of this clock and returns the
    output of this clock, which follows the counter DL + 1 clocks late."""

    def __init__(self, mem, last, aw, lb, k=K, dl=DL, lmax=LMAX):
        self.mem, self.last = mem, last
        self.aw, self.lb, self.k, self.dl, self.lmax = aw, lb, k, dl, lmax
        self.cbits = 1 << (k.bit_length())      # range of the issue/pop counters (> k)
        self.hc = [0] * (dl + 2)                 # counter history, hc[-1] = c(t-1)
        self.haddr = [(1 << aw) - 1] * (lb + 2)  # BRAM address history
        self.ra = 0                              # reader address
        self.iss = self.pops = 0                 # issue and pop counters
        self.wp = self.rp = 0                    # ring write and read counters
        self.slots = [(END, END)] * k            # the ring: a shift register, slots[0] newest
        self.hs = self.hl = 0                    # head: start and last tick
        self.hv = False
        self.since = 0                           # clocks since the last reset, saturating at dl
        self.out_reg = False

    @property
    def latency(self):
        return self.dl + 1

    def step(self, c, rst):
        k, dl, lmax = self.k, self.dl, self.lmax
        C = lambda n: c if n == 0 else self.hc[-n]          # c(t - n)
        cd = C(dl)                                          # compare counter
        mv = C(dl - 1) != C(dl)                             # Relational(c2, cdn, a!=b, latency 1)
        flushing = rst or self.since < lmax                 # a reset in the last lmax clocks: drop reads
        unblk = self.since == dl                            # the compare counter has reached the last reset

        q = self.mem[self.haddr[-(self.lb + 1)]]            # BRAM output, registered once
        push = q[0] != END and not flushing
        occ = (self.iss - self.pops) % self.cbits           # entries read and not yet played
        issue = not flushing and occ < k
        addr = self.ra if issue else (1 << self.aw) - 1
        nonempty = self.wp != self.rp
        m = self.slots[(self.wp - self.rp - 1) % k]         # oldest entry in the ring

        fire_ok = unblk and self.hv
        pop = fire_ok and cd == self.hl and mv
        ld = nonempty and ((not self.hv) or pop)
        out = self.out_reg

        # registers
        self.out_reg = fire_ok and self.hs <= cd <= self.hl
        if ld:
            self.hs, self.hl = m
        self.hv = False if rst else (ld or (self.hv and not pop))
        self.since = 0 if rst else min(self.since + 1, dl)
        if push:
            self.slots = [q] + self.slots[:-1]
        self.wp = 0 if rst else (self.wp + push) % k
        self.rp = 0 if rst else (self.rp + ld) % k
        self.iss = 0 if rst else (self.iss + issue) % self.cbits
        self.pops = 0 if rst else (self.pops + pop) % self.cbits
        if rst or (issue and self.ra == self.last):
            self.ra = 0
        elif issue:
            self.ra = (self.ra + 1) % (1 << self.aw)
        self.hc = self.hc[1:] + [c]
        self.haddr = self.haddr[1:] + [addr]
        return int(out)


def window(pulses, x):
    return int(any(a <= x < b for a, b in pulses))


def table(pulses, period):
    """What PulseGenInterface._table makes of pulses: joined, cut, (start, last)."""
    merged = []
    for a, b in sorted(p for p in pulses if p[1] > p[0]):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return [(a, min(b, period) - 1) for a, b in merged if a < period]


def memory(entries, aw):
    return list(entries) + [(END, END)] * ((1 << aw) - len(entries))


def simulate(pulses, period, cycles, lb, aw=5, run=None, reset=None, writes=None, **kw):
    """The counter and one output. The table of pulses is written and the
    counter reset at clock 0, as PulseGenInterface does.

    run(t): counter enabled; reset(t): the reset pulse (counter to 0 next clock,
    also while stopped); writes: {t: pulses} replaces the table (and 'last') at
    clock t. Returns [(c, out)] per clock and the output latency."""
    run = run or (lambda t: True)
    reset = reset or (lambda t: False)
    writes = dict(writes or {})
    writes.setdefault(0, pulses)
    m = None
    c = 0
    trace = []
    for t in range(cycles):
        if t in writes:
            entries = table(writes[t], period)
            assert len(entries) < 1 << aw
            mem, last = memory(entries, aw), max(len(entries) - 1, 0)
            if m is None:
                m = Output(mem, last, aw, lb, **kw)
            m.mem, m.last = mem, last
        rst = t == 0 or reset(t)
        trace.append((c, m.step(c, rst)))
        if rst:
            c = 0
        elif run(t):
            c = 0 if c == period - 1 else c + 1
    return trace, m.latency


def errors(trace, latency, pulses, skip=()):
    """Output clocks that differ from the ideal output, from the first one the
    reset at clock 0 reaches. pulses: the pulse list, or a function of the
    output clock giving it. skip: ranges of output clocks not checked."""
    want_pulses = pulses if callable(pulses) else (lambda t: pulses)
    bad = []
    for t in range(latency + 1, len(trace)):
        if any(lo <= t <= hi for lo, hi in skip):
            continue
        x = trace[t - latency][0]
        want = window(want_pulses(t), x)
        if trace[t][1] != want:
            bad.append((t, x, trace[t][1], want))
    return bad


def random_pulses(rng, period, n, dense=False):
    """n pulses in 0..period+few, as a user might enter them (unsorted, maybe
    overlapping); dense: 1-tick pulses and gaps are likely."""
    pulses = []
    for _ in range(n):
        if dense:
            a = rng.randrange(0, period + 2)
            b = a + rng.choice([1, 1, 1, 2, 3])
        else:
            a, b = sorted(rng.sample(range(0, period + 3), 2))
        pulses.append((a, b))
    rng.shuffle(pulses)
    return pulses


# ---------------------------------------------------------------- tests

def test_random(lb, rng, **kw):
    """Random tables, dense or not, with stops of 1..30 clocks."""
    total = 0
    for period in (MIN_PERIOD, 5, 6, 7, 9, 13, 30, 57, 200):
        for n in range(0, 12):
            for dense in (False, True):
                ps = random_pulses(rng, period, n, dense)
                total += 1
                stops = set()
                cycles = period * 5 + 120
                for t in range(cycles):
                    if rng.random() < 0.01:
                        stops.update(range(t, t + rng.randint(1, 30)))
                trace, lat = simulate(ps, period, cycles, lb, run=lambda t: t not in stops, **kw)
                bad = errors(trace, lat, ps)
                assert not bad, f"lb={lb} period={period} pulses={ps}: {bad[:3]}"
    return total


def test_edges(lb, **kw):
    """Hand-picked tables: the densest patterns, pulses at both period ends,
    every tick on, a full table, an empty one."""
    cases = []
    for p in (MIN_PERIOD, 5, 8, 20):
        cases += [(p, [(0, 1)]), (p, [(p - 1, p)]), (p, [(0, p)]), (p, [(0, p + 50)]),
                  (p, [(i, i + 1) for i in range(0, p, 2)]),          # 1 tick on, 1 off
                  (p, [(i, i + 1) for i in range(1, p, 2)]),
                  (p, [(0, 1), (p - 1, p)]),                           # touching across the wrap
                  (p, [(0, 1), (2, p)]), (p, []), (p, [(p, p + 4)])]   # never reached
    cases.append((70, [(2 * i, 2 * i + 1) for i in range(31)]))       # a full table (aw=5)
    cases.append((62, [(2 * i, 2 * i + 1) for i in range(31)]))       # ... ending at the period end
    for p, ps in cases:
        trace, lat = simulate(ps, p, 6 * p + 150, lb, **kw)
        bad = errors(trace, lat, ps)
        assert not bad, f"lb={lb} period={p} pulses={ps}: {bad[:3]}"
    return len(cases)


def test_resets(lb, seed, **kw):
    """Counter resets while running (and 1-clock stops): exact, except the DL
    counter values before each reset, which never reach the output."""
    rng = random.Random(seed)
    period = 64
    P = [(0, 1), (2, 3), (11, 20), (30, 33), (40, 64)]
    draws = [rng.random() for _ in range(6000)]
    resets = [t for t in range(1, 6000) if draws[t] < 0.003]
    trace, lat = simulate(P, period, 6000, lb, reset=lambda t: draws[t] < 0.003,
                          run=lambda t: not 0.003 <= draws[t] < 0.01, **kw)
    bad = errors(trace, lat, P, skip=[(r + 1, r + lat) for r in resets])
    assert not bad, f"lb={lb} seed={seed}: {bad[:3]}"


def test_change_while_stopped(lb, seed, **kw):
    """Stop at a random point, write another table, reset the counter, start
    again at once or later: the output follows the new table as soon as the
    reset reaches it (PulseGenInterface._commit)."""
    rng = random.Random(seed)
    period = 40
    tabs = [[(0, 3), (11, 30), (31, 32), (38, 45)],
            [(i, i + 1) for i in range(0, 40, 2)],
            [], [(0, 40)], [(39, 40)], [(5, 6)]]
    lat = kw.get("dl", DL) + 1
    stops, resets, writes, skip, changes = set(), set(), {}, [], [(0, 0)]
    cur = 0
    t = period * 2
    while t < 8000:
        t += rng.randint(20, 300)                        # run, then stop at t
        write_at = t + rng.randint(0, 30)                # tables written while stopped
        reset_at = write_at + rng.randint(1, 5)          # then the counter is reset
        start_at = reset_at + rng.randint(0, 40)
        stops.update(range(t, start_at))
        cur = rng.choice([i for i in range(len(tabs)) if i != cur])
        writes[write_at] = tabs[cur]
        resets.add(reset_at)
        changes.append((write_at, cur))
        skip.append((write_at, reset_at + lat))
        t = start_at

    def want(t):                                         # the table written last before output clock t
        idx = 0
        for at, i in changes:
            if at <= t:
                idx = i
        return tabs[idx]

    trace, lat = simulate(tabs[0], period, 8000, lb, run=lambda t: t not in stops,
                          reset=lambda t: t in resets, writes=writes, **kw)
    bad = errors(trace, lat, want, skip=skip)
    assert not bad, f"lb={lb} seed={seed}: {bad[:3]}"


def run_all(lb, **kw):
    n = test_random(lb, random.Random(lb), **kw)
    n += test_edges(lb, **kw)
    for seed in range(10):
        test_resets(lb, seed, **kw)
        test_change_while_stopped(lb, seed, **kw)
    return n


if __name__ == "__main__":
    failed = False
    for lb in range(1, LMAX + 1):
        try:
            n = run_all(lb)
            print(f"BRAM read latency {lb}: {n} tables, 20 runs of resets and table changes: ok")
        except AssertionError as e:
            failed = True
            print(f"BRAM read latency {lb}: FAIL {e}")
    sys.exit(1 if failed else 0)
