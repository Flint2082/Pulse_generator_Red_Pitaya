from packages.fpga_interface import FPGAInterface
import os
import csv
import re

class PulseGenInterface:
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

        print("Newest file", self.fpg_file)
 
        try:
            self.fpga = FPGAInterface()
            self.fpga.load_register_map(self.fpg_file)
            self.MAX_PULSES_PER_OUTPUT = self.count_pulse_registers()
            self.fpga_clock_freq_Hz = self.fpga.get_clock_freq(self.fpg_file)
            self.fpga.test_fpga_interface("counter_en")
        except Exception as e:
            print(f"INFO: Failed to upload FPGA program: {e}")
            raise
        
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
            print(f"INFO: Error loading bitstream: {result.get('message', result.get('stderr', 'Unknown error'))}")
        else:
            print(f"INFO: Bitstream loaded successfully: {result.get('stdout', '')}")
        
    def start(self):
        if(self.fpga.read_register("counter_en") == 1):
            print("INFO: Pulse generator is already running")
            return
        self.fpga.write_register("counter_en", 1)
        print("INFO: Starting pulse generator")
    
    def stop(self):
        if(self.fpga.read_register("counter_en") == 0):
            print("INFO: Pulse generator is already stopped")
            return
        self.fpga.write_register("counter_en", 0)
        print("INFO: Stopping pulse generator")
    
    def get_status(self):
        self.fpga.read_register("is_running")
        status = "running" if self.fpga.read_register("is_running") == 1 else "stopped"
        print(f"INFO: Pulse generator is currently {status}")
        return status
    
    def reset(self):
        self.fpga.write_register("reset", 1)
        print("INFO: Resetting pulse generator")
        self.fpga.write_register("reset", 0)
    
    def time_to_ticks(self, time_sec):
        # Round to the nearest tick (half up, like Math.round in the web GUI);
        # int() alone truncates float errors such as 28.999999999999996 to 28
        return int(time_sec * self.fpga_clock_freq_Hz + 0.5)
    
    def ticks_to_time(self, ticks):
        return ticks / self.fpga_clock_freq_Hz
    
    def set_period(self, period_length_ticks):
        if period_length_ticks <= 0:
            raise ValueError("Period length must be greater than 0")
        if period_length_ticks > 2**32 - 1:
            raise ValueError(f"Period length must be less than {2**32 - 1}")
        print(f"INFO: Setting period length to {self.ticks_to_time(period_length_ticks)} seconds ({period_length_ticks} ticks)")
        self.fpga.write_register("period", period_length_ticks)
        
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
    
    def set_pulse(self, output_idx, pulse_idx, start, stop):
        # Validate inputs
        if stop < start:
            raise ValueError("Stop time must be greater than start time")
        if output_idx > self.NUM_OUTPUTS:
            raise ValueError(f"Output index must be no greater than {self.NUM_OUTPUTS}")
        if output_idx < 1:
            raise ValueError("Output index must be at least 1, as the lowest output is 1")
        if pulse_idx >= self.MAX_PULSES_PER_OUTPUT[output_idx]:
            raise ValueError(f"Pulse index of output {output_idx} must be less than {self.MAX_PULSES_PER_OUTPUT[output_idx]}")
        
        # Write to FPGA registers
        self.fpga.write_register(f"out_{output_idx}_start_{pulse_idx}", start)
        self.fpga.write_register(f"out_{output_idx}_stop_{pulse_idx}", stop)
        
        print(f"INFO: Writing pulse to output {output_idx}, pulse {pulse_idx}: start={start}, stop={stop}")  
    
    def set_pulse_train(self, output_idx, pulse_train):
        for pulse_idx, pulse in enumerate(pulse_train):
            self.set_pulse(output_idx, pulse_idx, pulse[0], pulse[1])
    
    
    def set_pulse_trains(self, pulse_trains):
        for output_idx, pulse_train in enumerate(pulse_trains):
            if output_idx == 0:
                self.set_period(pulse_train[0][1])  # Set period using stop time of first pulse
            else:
                self.set_pulse_train(output_idx, pulse_train)


    # load pulse trains from a file with format:
    # output_idx,start_ticks,stop_ticks
    # where out_idx 0 corresponds to the max counter value (i.e. the period) 
    def get_pulse_data_from_file(self, file_path):
        if not os.path.isfile(file_path):
            raise ValueError(f"File {file_path} does not exist")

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
        for pulse_idx in range(self.MAX_PULSES_PER_OUTPUT[output_idx]):
            self.set_pulse(output_idx, pulse_idx, 0, 0)
        print(f"INFO: Cleared output {output_idx}")
    
    def clear_all_outputs(self):
        for output_idx in range(1, self.NUM_OUTPUTS + 1):
            self.clear_output(output_idx)
        print("INFO: Cleared all outputs")
