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

### 1. Build and push the bitstream
After implementation has finished, run this on the build machine, with the Vivado/Vitis settings sourced so `bootgen` is on the PATH:

```bash
./tools/generate_and_push.sh "feat: 64 pulses on every output"
```

The commit message is required. [`tools/generate_and_push.sh`](tools/generate_and_push.sh) converts `myproj.runs/impl_1/top.bit` to `bitstream/top.bit.bin` with Bootgen. It commits that file together with the newest `.fpg` register map from `model_composer/pulse_generator/outputs/` and the tracked `.slx` models it was built from, then pushes.

Always commit those three together: the server loads the newest `.fpg` as the register map for the bitstream next to it. Only one `.fpg` is tracked, so the script untracks the previous one (it stays on disk, and in the git history). The script also warns when a model has unsaved Simulink changes, because only the saved version is committed. It lists any `.slx` that is not tracked yet; `git add` it once if the design uses it.

Paths default to the repository the script is in. You can override them with the `PROJECT_DIR`, `TARGET_DIR`, `BITSTREAM_DIR`, `FPG_SEARCH_DIR` and `MODEL_DIR` environment variables.

### 2. Update the Red Pitaya

```bash
cd /root/Pulse_generator_Red_Pitaya
git pull
sudo systemctl restart pulsegen.service
```

Then press **Reload Bitstream** in the GUI to program the FPGA with the new `bitstream/top.bit.bin`.

