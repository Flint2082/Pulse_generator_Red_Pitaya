from packages.event_log import source
from packages.fpga_interface import FPGAInterface
import os
import csv
import re

# End marker in a pulse table: the counter never reaches it
TABLE_END = 0xFFFFFFFF
TABLE_FORMAT = 3   # pulse_table_info >> 24 of the table design this code drives
MIN_PERIOD = 4     # the top-level counter wraps only for periods of 4 ticks or more

log_run, log_pulses, log_fpga = source("RUN"), source("PULSES"), source("FPGA")


class Refused(ValueError):
    """The request cannot be carried out; nothing was changed. The message says why."""


class PulseGenInterface:
    """Controls the pulse generator bitstream. Two FPGA designs are supported,
    chosen by what the .fpg lists (model_composer/build_pulse_generator.m):

    - table: every output reads its pulses from two shared BRAMs, out_<k>_start
      and out_<k>_stop (first and last tick of each pulse), and the register
      out_<k>_last (index of its last pulse). Any pulses work; the tables and
      the period change only while the generator is stopped: they are
      rewritten, then the counter is reset, so the next start begins a period
      with the new pulses (tools/pulse_table_model.py). This class keeps the
      pulses of every output (self._slots, indexed like the GUI's pulse
      numbers) and rewrites all tables on a change.
    - registers: one start/stop register pair per pulse (out_<k>_start_<p>),
      written directly.
    """

    def __init__(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        directory = os.path.join(base_dir, "..", "..", "model_composer", "pulse_generator", "outputs")
        self.fpg_file = max(
            (os.path.join(directory, f) for f in os.listdir(directory)),
            key=os.path.getmtime
        )

        # Constants (MAX_PULSES_PER_OUTPUT, {output_idx: count}, is read from the register map below)
        self.NUM_OUTPUTS = 3

        self.BITSTREAM_PATH = os.path.join(base_dir, "root", "top.bit.bin")

        self._running = False     # a run was started here and has not been seen to end

        try:
            self.fpga = FPGAInterface()
            self.fpga.load_register_map(self.fpg_file)
            self.fpga_clock_freq_Hz = self.fpga.get_clock_freq(self.fpg_file)
            self.table_mode = "out_1_start" in self.fpga.register_map
            if self.table_mode:
                self._init_table()
            else:
                self.MAX_PULSES_PER_OUTPUT = self.count_pulse_registers()
            self.fpga.test_fpga_interface("counter_en")
        except Exception as e:
            log_fpga.error("Could not set up the FPGA interface: %s", e)
            raise
        log_fpga.info("Ready: %s, %s pulses on outputs 1 to %d", os.path.basename(self.fpg_file),
                      "/".join(map(str, self.MAX_PULSES_PER_OUTPUT.values())), self.NUM_OUTPUTS)

    # Number of start/stop register pairs of each output in the loaded design, as {output_idx: count}
    # (set in Simulink by model_composer/build_pulse_generator.m)
    def count_pulse_registers(self):
        counts = {}
        for output_idx in range(1, self.NUM_OUTPUTS + 1):
            starts = [name for name in self.fpga.register_map if re.fullmatch(rf"out_{output_idx}_start_\d+", name)]
            if not starts:
                raise ValueError(f"No pulse registers (out_{output_idx}_start_<p>) found in register map")
            counts[output_idx] = len(starts)
        return counts

    def load_bitstream(self):
        result = self.fpga.load_bitstream()
        if result["status"] == "error":
            log_fpga.error("Could not load the bitstream: %s", result["message"])
            return
        self._running = False
        log_fpga.info("Bitstream loaded; the pulses, the period and the cycle limit are cleared")
        if self.table_mode:
            # A fresh bitstream starts with empty tables
            self._init_table()

    def start(self):
        if self.fpga.read_register("counter_en") == 1:
            if self.fpga.read_register("is_running") == 1:
                log_run.info("Start: already running")
            else:
                log_run.warning("Start: the cycle limit is already reached; Reset starts a new run")
            return
        self.fpga.write_register("counter_en", 1)
        self._running = True
        limit = self.get_cycle_config()
        log_run.info("Started: period %s%s", self._time(self.fpga.read_register("period")),
                     f", {limit['max_cycles']} cycles" if limit["enabled"] else "")

    def stop(self):
        if self.fpga.read_register("counter_en") == 0:
            log_run.debug("Stop: already stopped")
            return
        self.fpga.write_register("counter_en", 0)
        self._running = False
        log_run.info("Stopped after %d cycles", self.get_cycle_count())

    def get_status(self):
        running = self.fpga.read_register("is_running") == 1
        if self._running and not running:
            self._running = False
            log_run.info("Finished: cycle limit reached after %d cycles", self.get_cycle_count())
        elif running and not self._running and self.fpga.read_register("counter_en") == 1:
            # A finished run goes on when its cycle limit is raised or switched off
            self._running = True
            log_run.info("Running again, from cycle %d", self.get_cycle_count())
        return "running" if running else "stopped"

    def reset(self):
        self._reset()
        # With the start still on, a run that ended at its cycle limit starts again
        self._running = self.fpga.read_register("counter_en") == 1
        log_run.info("Counter and cycle count reset")

    def _reset(self):
        self.fpga.write_register("reset", 1)
        self.fpga.write_register("reset", 0)

    def _time(self, ticks):
        """A number of ticks as text: 50 ns, 1.25 µs, 3 ms."""
        seconds = self.ticks_to_time(ticks)
        for unit, scale in (("s", 1), ("ms", 1e-3), ("µs", 1e-6)):
            if seconds >= scale:
                return f"{seconds / scale:.9g} {unit}"
        return f"{seconds * 1e9:.9g} ns"

    def time_to_ticks(self, time_sec):
        # Round to the nearest tick (half up, like Math.round in the web GUI);
        # int() alone truncates float errors such as 28.999999999999996 to 28
        return int(time_sec * self.fpga_clock_freq_Hz + 0.5)

    def ticks_to_time(self, ticks):
        return ticks / self.fpga_clock_freq_Hz

    def _check_period(self, period_length_ticks):
        if period_length_ticks <= 0:
            raise Refused("Period length must be greater than 0")
        if period_length_ticks > 2**32 - 1:
            raise Refused(f"Period length must be less than {2**32 - 1}")
        if self.table_mode and period_length_ticks < MIN_PERIOD:
            raise Refused(f"Period length must be at least {MIN_PERIOD} ticks")

    def set_period(self, period_length_ticks):
        self._check_period(period_length_ticks)
        if self.table_mode:
            # The tables are cut at the period end, so they are rewritten with it
            self._commit(self._copy_slots(), period_length_ticks)
        else:
            self.fpga.write_register("period", period_length_ticks)
        log_pulses.info("Period set to %s (%d ticks)", self._time(period_length_ticks), period_length_ticks)

    def set_cycle_limit_enable(self, enabled):
        self.fpga.write_register("en_cycle_limit", 1 if enabled else 0)

    def set_max_cycles(self, max_cycles):
        self.fpga.write_register("max_cycles", max_cycles)

    def get_cycle_config(self):
        enabled = self.fpga.read_register("en_cycle_limit") == 1
        max_cycles = self.fpga.read_register("max_cycles")
        return {"enabled": enabled, "max_cycles": max_cycles}

    def get_cycle_count(self):
        return self.fpga.read_register("cycle_counter")

    def _check_pulse(self, output_idx, pulse_idx, start, stop):
        if stop < start:
            raise Refused("Stop time must be greater than start time")
        if start < 0:
            raise Refused("Start time must not be negative")
        if stop >= TABLE_END:
            raise Refused(f"Stop time must be less than {TABLE_END}")
        if output_idx > self.NUM_OUTPUTS:
            raise Refused(f"Output index must be no greater than {self.NUM_OUTPUTS}")
        if output_idx < 1:
            raise Refused("Output index must be at least 1, as the lowest output is 1")
        if pulse_idx < 0:
            raise Refused("Pulse index must not be negative")
        if pulse_idx >= self.MAX_PULSES_PER_OUTPUT[output_idx]:
            raise Refused(f"Pulse index of output {output_idx} must be less than {self.MAX_PULSES_PER_OUTPUT[output_idx]}")

    def set_pulse(self, output_idx, pulse_idx, start, stop):
        self._check_pulse(output_idx, pulse_idx, start, stop)

        if self.table_mode:
            slots = self._copy_slots()
            self._put(slots[output_idx], pulse_idx, start, stop)
            self._commit(slots)
        else:
            self._write_pulse(output_idx, pulse_idx, start, stop)

        if start == stop:
            log_pulses.info("Output %d, pulse %d removed", output_idx, pulse_idx)
        else:
            log_pulses.info("Output %d, pulse %d: %s long, from %s (ticks %d to %d)", output_idx, pulse_idx,
                            self._time(stop - start), self._time(start), start, stop)

    def _write_pulse(self, output_idx, pulse_idx, start, stop):
        """One pulse of the register design."""
        self.fpga.write_register(f"out_{output_idx}_start_{pulse_idx}", start)
        self.fpga.write_register(f"out_{output_idx}_stop_{pulse_idx}", stop)

    def set_pulse_train(self, output_idx, pulse_train):
        if not self.table_mode:
            for pulse_idx, (start, stop) in enumerate(pulse_train):
                self._check_pulse(output_idx, pulse_idx, start, stop)
                self._write_pulse(output_idx, pulse_idx, start, stop)
            log_pulses.info("Output %d: %d pulses set", output_idx, len(pulse_train))
            return
        # Pulses 0..n-1 of the output, other pulses unchanged, as one table change
        slots = self._copy_slots()
        for pulse_idx, (start, stop) in enumerate(pulse_train):
            self._check_pulse(output_idx, pulse_idx, start, stop)
            self._put(slots[output_idx], pulse_idx, start, stop)
        played = len(self._commit(slots)[output_idx])
        given = sum(stop > start for start, stop in slots[output_idx])
        log_pulses.info("Output %d: %d pulses set%s", output_idx, len(pulse_train),
                        f"; its {given} pulses play as {played}: some overlap, touch or start after the period"
                        if played < given else "")

    def set_pulse_trains(self, pulse_trains):
        if not self.table_mode:
            for output_idx, pulse_train in enumerate(pulse_trains):
                if output_idx == 0:
                    self.set_period(pulse_train[0][1])  # Set period using stop time of first pulse
                else:
                    self.set_pulse_train(output_idx, pulse_train)
            return
        # The period (stop time of the first entry) and pulses 0..n-1 of every output
        # as one change, checked together before anything is written
        period = pulse_trains[0][0][1]
        self._check_period(period)
        slots = self._copy_slots()
        for output_idx, pulse_train in enumerate(pulse_trains[1:], start=1):
            for pulse_idx, (start, stop) in enumerate(pulse_train):
                self._check_pulse(output_idx, pulse_idx, start, stop)
                self._put(slots[output_idx], pulse_idx, start, stop)
        self._commit(slots, period)
        log_pulses.info("Period set to %s, and %s pulses on outputs 1 to %d", self._time(period),
                        "/".join(str(len(train)) for train in pulse_trains[1:]), len(pulse_trains) - 1)


    # load pulse trains from a file with format:
    # output_idx,start_ticks,stop_ticks
    # where out_idx 0 corresponds to the max counter value (i.e. the period)
    def get_pulse_data_from_file(self, file_path):
        if not os.path.isfile(file_path):
            raise Refused(f"File {file_path} does not exist")

        # Create list of empty lists (one per output and one for the period)
        timing_data = [[] for _ in range(self.NUM_OUTPUTS + 1)]

        with open(file_path, "r") as csvfile:
            reader = csv.DictReader(csvfile, delimiter=",", skipinitialspace=True, strict=True)

            for row in reader:
                if not row["out_idx"] or not row["start_ticks"] or not row["stop_ticks"]:
                    continue
                output_idx = int(row["out_idx"])
                start_ticks = int(row["start_ticks"])
                stop_ticks = int(row["stop_ticks"])

                timing_data[output_idx].append((start_ticks, stop_ticks))

        return timing_data


    def get_pulse_data(self):
        pulse_data = {}
        for output_idx in range(self.NUM_OUTPUTS + 1):
            if output_idx == 0:
                period = self.fpga.read_register("period")
                pulse_data[0] = [(0, period)]
            elif self.table_mode:
                pulses = [(start, stop) for start, stop in self._slots[output_idx] if start != 0 or stop != 0]
                if pulses:
                    pulse_data[output_idx] = pulses
            else:
                for pulse_idx in range(self.MAX_PULSES_PER_OUTPUT[output_idx]):
                    start = self.fpga.read_register(f"out_{output_idx}_start_{pulse_idx}")
                    stop = self.fpga.read_register(f"out_{output_idx}_stop_{pulse_idx}")
                    if start != 0 or stop != 0:
                        if output_idx not in pulse_data:
                            pulse_data[output_idx] = []
                        pulse_data[output_idx].append((start, stop))

        return pulse_data

    def clear_output(self, output_idx):
        if self.table_mode:
            slots = self._copy_slots()
            slots[output_idx] = []
            self._commit(slots)
        else:
            self._clear_registers(output_idx)
        log_pulses.info("Output %d cleared", output_idx)

    def _clear_registers(self, output_idx):
        for pulse_idx in range(self.MAX_PULSES_PER_OUTPUT[output_idx]):
            self._write_pulse(output_idx, pulse_idx, 0, 0)

    def clear_all_outputs(self):
        if self.table_mode:
            self._commit({output_idx: [] for output_idx in range(1, self.NUM_OUTPUTS + 1)})
        else:
            for output_idx in range(1, self.NUM_OUTPUTS + 1):
                self._clear_registers(output_idx)
        log_pulses.info("All outputs cleared")

    # =========================================================
    # Pulse tables (table design)
    # =========================================================

    def _init_table(self):
        """Read the table geometry from the .fpg, and the current pulses from the
        FPGA. Without the table bitstream loaded (pulse_table_info unreadable)
        the tables stay unusable until load_bitstream."""
        self.MAX_PULSES_PER_OUTPUT = {}
        self._table_words = {}
        for output_idx in range(1, self.NUM_OUTPUTS + 1):
            sizes = {self.fpga.register_sizes.get(f"out_{output_idx}_{t}") for t in ("start", "stop")}
            if len(sizes) != 1 or None in sizes:
                raise ValueError(f"out_{output_idx}_start and out_{output_idx}_stop are missing or differ in size")
            if f"out_{output_idx}_last" not in self.fpga.register_map:
                raise ValueError(f"out_{output_idx}_last is missing from the register map")
            words = sizes.pop() // 4
            self._table_words[output_idx] = words
            self.MAX_PULSES_PER_OUTPUT[output_idx] = words - 1       # the last entry is the end marker
        self._slots = {output_idx: [] for output_idx in range(1, self.NUM_OUTPUTS + 1)}
        self._table_ready = False
        try:
            self._ensure_table_ready()
        except RuntimeError as e:
            log_fpga.warning("%s", e)

    def _ensure_table_ready(self):
        if self._table_ready:
            return
        info = self.fpga.read_register("pulse_table_info")
        if info >> 24 != TABLE_FORMAT:
            raise RuntimeError(f"The FPGA is not running the pulse table bitstream (pulse_table_info reads "
                               f"{info:#010x}); load the bitstream first")
        # The last entry of a table is always the end marker, unless it was never written:
        # a fresh bitstream comes up with zeros on the board, which the FPGA would play as
        # a 1-tick pulse at the start of every period. Empty such tables.
        fresh = any(self.fpga.read_words(f"out_{output_idx}_start", 1, words - 1) != [TABLE_END]
                    for output_idx, words in self._table_words.items())
        if not fresh:
            self._slots = self._read_tables()
        self._table_ready = True
        if fresh and self.fpga.read_register("is_running") == 0:
            self._commit(self._slots)

    def _read_tables(self):
        """The pulses in the tables, as {output_idx: [(start, stop), ...]} (as
        written: joined and cut at the period end)."""
        slots = {}
        for output_idx, n in self._table_words.items():
            starts = self.fpga.read_words(f"out_{output_idx}_start", n)
            lasts = self.fpga.read_words(f"out_{output_idx}_stop", n)
            pulses = []
            for start, last in zip(starts, lasts):
                if start == TABLE_END or start > last:
                    break
                pulses.append((start, last + 1))
            slots[output_idx] = pulses
        return slots

    def _copy_slots(self):
        self._ensure_table_ready()
        return {output_idx: list(pulses) for output_idx, pulses in self._slots.items()}

    @staticmethod
    def _put(slots, pulse_idx, start, stop):
        if pulse_idx >= len(slots):
            slots.extend([(0, 0)] * (pulse_idx + 1 - len(slots)))
        slots[pulse_idx] = (start, stop)
        while slots and slots[-1] == (0, 0):
            slots.pop()

    def _table(self, output_idx, slots, period):
        """The table of one output, as [(start, last tick), ...]: its pulses
        sorted, overlapping or touching ones joined, those starting at or after
        the period end dropped and the last one cut at the period end (the same
        output). The FPGA plays any such table. Raises ValueError if it does not
        fit."""
        merged = []
        for start, stop in sorted((start, stop) for start, stop in slots if stop > start):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
            else:
                merged.append((start, stop))
        table = [(start, min(stop, period) - 1) for start, stop in merged if start < period]
        capacity = self.MAX_PULSES_PER_OUTPUT[output_idx]
        if len(table) > capacity:
            raise Refused(f"Output {output_idx} has {len(table)} pulses in a period; its table holds {capacity}")
        return table

    def _commit(self, slots, period=None):
        """Check the tables of all outputs, write them (and the period, if given),
        and reset the counter and the cycle count, so the next start begins a
        period with the new pulses. Only while the generator is stopped: the
        outputs read the tables while it runs. Returns the tables."""
        self._ensure_table_ready()
        if self.fpga.read_register("is_running") == 1:
            what = "the period" if period is not None and slots == self._slots else "the pulses"
            raise Refused(f"Stop the pulse generator before changing {what}")
        tables = {output_idx: self._table(output_idx, slots[output_idx],
                                          self.fpga.read_register("period") if period is None else period)
                  for output_idx in range(1, self.NUM_OUTPUTS + 1)}

        if period is not None:
            self.fpga.write_register("period", period)
        # A run that stopped at its cycle limit still has counter_en set; clear it,
        # or the reset below would start a new run
        self.fpga.write_register("counter_en", 0)
        for output_idx, entries in tables.items():
            fill = [TABLE_END] * (self._table_words[output_idx] - len(entries))
            self.fpga.write_words(f"out_{output_idx}_start", [start for start, _ in entries] + fill)
            self.fpga.write_words(f"out_{output_idx}_stop", [last for _, last in entries] + fill)
            # An empty table keeps 0: its entry 0 is the end marker, which the FPGA skips
            self.fpga.write_register(f"out_{output_idx}_last", max(len(entries) - 1, 0))
        self._slots = slots
        # The reset empties the FPGA's pulse queues and starts every output at its
        # first pulse (tools/pulse_table_model.py, test_change_while_stopped)
        self._reset()
        if self.fpga.read_register("tick_counter") != 0:
            raise RuntimeError("The pulses were written, but the counter did not go to 0 on reset while "
                               "stopped, so the outputs may not start at their first pulse")
        self._running = False
        return tables
