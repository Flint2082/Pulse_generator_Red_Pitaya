# Red Pitaya Pulse Generator 
A browser-controlled pulse generator for the Red Pitaya platform.  
The system provides deterministic FPGA-timed pulse generation for laboratory and optics experiments through a FastAPI backend and web GUI.

## Features

- FPGA-timed pulse generation
- 3 configurable output channels
- Browser-based control GUI
- CSV import/export of pulse configurations
- Python client library for scripting and automation

## Architecture

The project consists of three layers:

1. FPGA bitstream
   - Generates deterministic output timing

2. Python backend (FastAPI)
   - Controls FPGA registers
   - Exposes REST API endpoints

3. Browser GUI
   - Provides visualization and control interface
   - Displays pulse timing and system state

## Quick Start
Assumes your Red Pitaya is already set up and running
1. Power on your Red Pitaya 
2. Connect your computer to the red pitaya network (e.g. via Ethernet)
3. Access the web GUI at `http://rp-f0XXXX.local:8000` (replace `XXXX' with the last 4 digits of your Red Pitaya's MAC address)
4. Use the GUI to configure pulse parameters and start/stop the generator

## Pulse timing
Times are counted in ticks of the 200 MHz FPGA clock (5 ns). Each output holds a table of pulses; the GUI shows how many fit (set when the FPGA design is built, see below). There are no timing rules: a pulse may be 1 tick long, 1 tick after the one before, and run up to the end of the period. Pulses that overlap or touch are joined into one; a pulse that runs past the end of the period is cut there, and one that starts after it is left out (and kept, in case the period grows). The period is at least 4 ticks.

The pulses and the period can only be changed while the generator is stopped; the server refuses a change while it runs and says why. After a change the server resets the counter and the cycle count, so the next start begins at the start of a period with the new pulses.

This holds for the pulse table design. With a bitstream of the older register design (one register pair per pulse) the pulses and the period can also be changed while running; the server detects which design is loaded.


<br>

# Fresh Setup
Instructions for setting up your new Red Pitaya.

### 1. Clone repository and install dependencies

```bash
git clone https://github.com/Flint2082/Pulse_generator_Red_Pitaya.git
cd Pulse_generator_Red_Pitaya

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Create Service File

```bash
sudo nano /etc/systemd/system/pulsegen.service
```

Add:

```ini
[Unit]
Description=Pulse Generator Startup Service
After=network-online.target multi-user.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/Pulse_generator_Red_Pitaya/src/

ExecStart=/root/Pulse_generator_Red_Pitaya/.venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 8000

Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

### 2. Enable and Start Service

```bash
sudo systemctl daemon-reload
sudo systemctl enable pulsegen.service
sudo systemctl start pulsegen.service
```

### 3. Useful Commands

Check status:

```bash
sudo systemctl status pulsegen.service
```

View logs:

```bash
journalctl -u pulsegen.service -f
```

Stop service:

```bash
sudo systemctl stop pulsegen.service
```


<br>

# Changing the FPGA design
The models in [`model_composer/`](model_composer) are built with the CASPER toolflow on Vivado / Model Composer under Linux. [`build_pulse_generator.m`](model_composer/build_pulse_generator.m) sets the number of pulses per output.

### 1. Set the number of pulses
In MATLAB on the build machine, with the CASPER toolflow started:

```matlab
cd model_composer
build_pulse_generator(511)             % 511 pulses on every output
build_pulse_generator([511 511 63])    % or one count per output
```

The script rebuilds the inside of the subsystems `out_1`..`out_3` and saves `pulse_generator.slx`. Each output keeps its pulses in two CASPER shared BRAMs, `out_<k>_start` and `out_<k>_stop` (the first and the last tick of each pulse), and the register `out_<k>_last` (the index of its last pulse). A reader runs ahead through the table, one entry per clock, into a ring of 8 registers; one comparator plays the oldest entry against a delayed copy of the counter and moves on to the next when it ends. That way the next pulse is always ready, however short the pulses and gaps. The logic stays the same size for any pulse count; only the BRAM grows. 511 pulses on every output use about 3 BRAM36 blocks in total, 1023 use 6 (the Red Pitaya's FPGA has 60).

The server writes the tables only while the generator is stopped, then resets the counter, which also empties the rings and starts every output at its first pulse. The first build adds the register `pulse_table_info` at the top level (the server checks the table format in it) and feeds the counter reset `rst` into every `out_<k>`.

Read what the script prints. It stops with an error if the shared BRAM block of the installed CASPER version has other ports than the logic expects. It also reports the BRAM's read latency, which must be at most 6 clocks, and warns if it cannot tell. After implementation, check in Vivado that timing is met at 200 MHz. The outputs follow the counter 20 clocks (100 ns) late, all three alike.

[`tools/pulse_table_model.py`](tools/pulse_table_model.py) models the table logic clock by clock, signal by signal, and tests it, with pulses and gaps down to 1 tick, stops, resets and table changes while stopped, for BRAM read latencies of 1 to 6 clocks. Run it after changing the logic in `build_pulse_generator.m`, and keep the two in step:

```bash
python tools/pulse_table_model.py
```

`build_pulse_generator(64, 'registers')` builds the older design instead: one start/stop register pair per pulse, which can also be changed while running, but the logic grows with every pulse.

### 2. Build and push the bitstream
After implementation has finished, run this on the build machine, with the Vivado/Vitis settings sourced so `bootgen` is on the PATH:

```bash
./tools/generate_and_push.sh "feat: 64 pulses on every output"
```

The commit message is required. [`tools/generate_and_push.sh`](tools/generate_and_push.sh) converts `myproj.runs/impl_1/top.bit` to `bitstream/top.bit.bin` with Bootgen. It commits that file together with the newest `.fpg` register map from `model_composer/pulse_generator/outputs/` and the tracked `.slx` models it was built from, then pushes.

Always commit those three together: the server loads the newest `.fpg` as the register map for the bitstream next to it. Only one `.fpg` is tracked, so the script untracks the previous one (it stays on disk, and in the git history). The script also warns when a model has unsaved Simulink changes, because only the saved version is committed. It lists any `.slx` that is not tracked yet; `git add` it once if the design uses it.

Paths default to the repository the script is in. You can override them with the `PROJECT_DIR`, `TARGET_DIR`, `BITSTREAM_DIR`, `FPG_SEARCH_DIR` and `MODEL_DIR` environment variables.

### 3. Update the Red Pitaya

```bash
cd /root/Pulse_generator_Red_Pitaya
git pull
sudo systemctl restart pulsegen.service
```

Then press **Reload Bitstream** in the GUI to program the FPGA with the new `bitstream/top.bit.bin`.

#### Without internet
If the Red Pitaya has no internet, carry the update over on a USB drive as a git bundle: one file that holds the repository, which the Red Pitaya pulls from as it would from GitHub. Make it on a PC whose copy of the repository is up to date (`git pull` first). With a FAT32 drive plugged in as `E:`:

```powershell
git -C <path to this repository> bundle create E:\pulsegen.bundle main
```

Then on the Red Pitaya:

```bash
lsblk                                   # find the USB drive, usually sda1
sudo mkdir -p /mnt/usb
sudo mount /dev/sda1 /mnt/usb
cd /root/Pulse_generator_Red_Pitaya
git pull /mnt/usb/pulsegen.bundle main
sudo umount /mnt/usb
sudo systemctl restart pulsegen.service
```

and press **Reload Bitstream** in the GUI. If the PC can reach the Red Pitaya over the network, you can skip the USB drive: `scp` the bundle to `/root/` and pull from `/root/pulsegen.bundle` instead.

This needs the git checkout from [Fresh Setup](#fresh-setup); a copy without its `.git` folder can only be replaced as a whole. Python packages cannot come along this way: if `requirements.txt` changes, the Red Pitaya needs internet once to install them.

