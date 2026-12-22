// Automatically support both local Live Server and Red Pitaya hosting.
const API_BASE = (
    window.location.hostname === 'localhost' ||
    window.location.hostname === '127.0.0.1'
)
    ? 'http://rp-f0f1b4.local:8000/api' // to match RP adress for local hosting
    : '/api';

async function apiFetch(path, options = {}) {
    const res = await fetch(`${API_BASE}${path}`, options);

    let errorText = `HTTP ${res.status}`;

    // Try to extract JSON error body
    let body = null;

    try {
        body = await res.json();
    } catch {
        // ignore JSON parse failure
    }

    if (!res.ok) {

        if (body?.detail) {
            errorText = body.detail;
        } else if (body) {
            errorText = JSON.stringify(body);
        }

        throw new Error(errorText);
    }

    return body;
}

// ==========================
// DATA FETCHING
// ==========================

// Fetch the log lines this page does not have yet
async function getLogs() {
    const data = await apiFetch(`/get_log_lines?after=${lastLogNumber}&run=${logRun}`);

    // After a restart of the server the numbers start at 1 again
    if (data.run !== logRun) {
        logRun = data.run;
        lastLogNumber = 0;
    }

    addLogLines(data.lines);
    lastLogNumber = data.lines.at(-1)?.n ?? lastLogNumber;
}

async function getSystemInfo() {
    const data = await apiFetch('/get_system_info');

    window._clockFrequencyHz = data.fpga_clock_freq;

    document.getElementById('fpgaFile').textContent = data.fpg_file;
    document.getElementById('clockFreq').textContent =
        (data.fpga_clock_freq / 1e6).toFixed(0) + ' MHz';

    document.getElementById('numOutputs').textContent = data.num_outputs;

    // Available pulses per output: [output 1, output 2, ...]
    window._maxPulses = data.max_pulses_per_output;

    updateInputLimits(data);
    renderPulseUsage();

    return data;
}

async function getStatus() {
    const data = await apiFetch('/get_status');

    const el = document.getElementById('statusIndicator');

    el.textContent = data.status.toUpperCase();

    el.classList.remove('status-running', 'status-stopped', 'status-idle');

    if (data.status === 'running') {
        el.classList.add('status-running');
    } else if (data.status === 'stopped') {
        el.classList.add('status-stopped');
    } else {
        el.classList.add('status-idle');
    }

    return data;
}

async function  getPulseData() {
    const data = await apiFetch('/get_pulse_config');
    const periodTicks = data.pulse_data[0][0][1];
    const clockHz = window._clockFrequencyHz;

    if (clockHz) {
        const seconds =
            periodTicks / clockHz;

        document.getElementById('period').textContent =
            formatTime(seconds);
    } else {
        document.getElementById('period').textContent =
            `${periodTicks} ticks`;
    }

    window._pulseData = data.pulse_data;
    renderPulseUsage();

    return data.pulse_data;
}

async function getCycleCount() {
    const data = await apiFetch('/get_cycle_count');

    document.getElementById('cycleCount').textContent =
        data.cycle_count.toLocaleString();

    return data.cycle_count;
}

// ==========================
// DYNAMIC UI UPDATES
// ==========================

function updateInputLimits(systemInfo) {
    document.getElementById('outputIdx').max = systemInfo.num_outputs;
    updatePulseIdxLimit();
}

// Limit the pulse index input to the pulses available on the selected output
function updatePulseIdxLimit() {
    const maxPulses = window._maxPulses;
    if (!maxPulses) return;

    const outputIdx = parseInt(document.getElementById('outputIdx').value);
    const available = maxPulses[outputIdx - 1] ?? Math.max(...maxPulses);

    document.getElementById('pulseIdx').max = available - 1;
}

document.getElementById('outputIdx').addEventListener('input', updatePulseIdxLimit);

// Show "used / available" pulses for each output.
// A pulse slot counts as used when its start or stop is non-zero (as in get_pulse_data).
function renderPulseUsage() {
    const maxPulses = window._maxPulses;
    if (!maxPulses) return;

    const pulseData = window._pulseData || {};
    const container = document.getElementById('pulseUsage');
    container.innerHTML = '';

    maxPulses.forEach((available, i) => {
        const used = (pulseData[i + 1] || []).length;

        const row = document.createElement('div');
        row.className = 'output-row';

        const label = document.createElement('span');
        label.className = 'label';
        label.textContent = `Pulses output ${i + 1}`;

        const value = document.createElement('span');
        value.className = 'value';
        value.style.whiteSpace = 'nowrap';
        value.textContent = `${used} / ${available}`;

        row.append(label, value);
        container.append(row);
    });
}

function formatTime(seconds) {

    if (seconds >= 1) {
        return `${seconds.toFixed(3)} s`;
    }

    if (seconds >= 1e-3) {
        return `${(seconds * 1e3).toFixed(3)} ms`;
    }

    if (seconds >= 1e-6) {
        return `${(seconds * 1e6).toFixed(3)} µs`;
    }

    return `${(seconds * 1e9).toFixed(3)} ns`;
}

// ==========================
// CYCLE LIMIT HANDLING
// ==========================

async function handleCycleSubmit(event) {
    event.preventDefault();

    await updateCycleLimit();
}


async function updateCycleLimit() {

    const input = document.getElementById('maxCycleCount');
    const button = document.getElementById('cycleLimitEnabled');

    const currentlyEnabled =
        button.textContent.includes('Disable');

    const newEnabledState = !currentlyEnabled;

    const maxCycles = parseInt(input.value);

    try {

        await apiFetch('/set_cycle_limit', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },

            body: JSON.stringify({
                enabled: newEnabledState,
                max_cycles: isNaN(maxCycles)
                    ? 0
                    : maxCycles
            })
        });

        await refreshCycleLimitUI();

    } catch (err) {

        console.error('Failed to update cycle limit:', err);

        alert(
            err.message ||
            'Failed to update cycle limit'
        );
    }
}


async function refreshCycleLimitUI() {
    try {
        const data = await apiFetch('/get_cycle_config');

        const button = document.getElementById('cycleLimitEnabled');
        const input = document.getElementById('maxCycleCount');
        const limitDisplay = document.getElementById('cycleLimit');

        const enabled = data.enabled;

        // --------------------------
        // button state
        // --------------------------

        button.textContent =
            enabled
                ? 'Disable Limit'
                : 'Enable Limit';


        // --------------------------
        // displayed value
        // --------------------------
        if (!enabled) {

            limitDisplay.textContent = 'Disabled';
        } else if (
            data.max_cycles !== null &&
            data.max_cycles !== undefined
        ) {

            input.value = data.max_cycles;

            limitDisplay.textContent =
                data.max_cycles.toLocaleString();

        } else {

            limitDisplay.textContent = '-';
        }

    } catch (err) {

        console.error(
            'Failed to refresh cycle limit UI:',
            err
        );
    }
}


async function toggleCycleLimit() {

    await updateCycleLimit();
}


// ==========================
// CSV FILE HANDLING
// ==========================

async function uploadCSV() {
    const fileInput = document.getElementById('csvFile');

    if (!fileInput.files.length) {
        alert('Select a CSV file first');
        return;
    }

    const file = fileInput.files[0];
    const text = await file.text();

    const lines = text.split('\n');

    const pulseMap = {}; // { output_idx: [[start, stop], ...] }
    let period = null;

    for (let line of lines) {
        line = line.trim();

        // skip empty or header
        if (!line || line.startsWith('out_idx')) continue;

        const parts = line.split(',').map(s => s.trim());

        if (parts.length < 3) continue;

        const out_idx = parseInt(parts[0]);
        const start = parseInt(parts[1]);
        const stop = parseInt(parts[2]);

        if ([out_idx, start, stop].some(isNaN)) {
            console.warn('Invalid row skipped:', line);
            continue;
        }

        // PERIOD
        if (out_idx === 0) {
            period = stop;
            continue;
        }

        if (!pulseMap[out_idx]) {
            pulseMap[out_idx] = [];
        }

        pulseMap[out_idx].push([start, stop]);
    }

    try {
        await clearOutputs();

        // 1. Set period FIRST
        if (period !== null) {
            await apiFetch('/set_period', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ period_length_ticks: period })
            });
        }

        // 2. Send each output via set_pulse_train
        for (const [output_idx, pulses] of Object.entries(pulseMap)) {

            // sort pulses (important)
            pulses.sort((a, b) => a[0] - b[0]);

            await apiFetch('/set_pulse_train', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    output_idx: Number(output_idx),
                    pulse_train: pulses
                })
            });
        }

        await refresh();

    } catch (err) {
        console.error('CSV upload failed:', err);
        alert(`Failed to apply CSV: ${err.message}`);
        await refresh();
    }
}

async function downloadCSV() {
    try {
        const pulseData = await getPulseData();

        let csv = 'out_idx,start_ticks,stop_ticks\n';

        // Period (output 0)
        if (pulseData[0] && pulseData[0][0]) {
            const period = pulseData[0][0][1];
            csv += `0,0,${period}\n\n`;
        }

        // Outputs
        for (const [output_idx, pulses] of Object.entries(pulseData)) {
            if (output_idx == 0) continue;

            pulses.forEach(([start, stop]) => {
                csv += `${output_idx},${start},${stop}\n`;
            });

            csv += '\n';
        }

        const blob = new Blob([csv], { type: 'text/csv' });
        const url = window.URL.createObjectURL(blob);

        const a = document.createElement('a');
        a.href = url;
        a.download = 'pulse_config.csv';
        a.click();

        window.URL.revokeObjectURL(url);

    } catch (err) {
        console.error('Download failed:', err);
        alert('Failed to download CSV');
    }
}

// ==========================
// LOG PANEL
// ==========================

const MAX_LOG_LINES = 1000;

let logRun = '';           // which run of the server the numbers below belong to
let lastLogNumber = 0;     // number of the newest line on this page

// lines: [{ age, level, source, message }], age in seconds. The time shown is this
// computer's: the Red Pitaya's own clock can be days off.
function addLogLines(lines) {
    if (!lines.length) return;

    const panel = document.getElementById('logPanel');

    lines.forEach(({ age, level, source, message }) => {
        const time = new Date(Date.now() - age * 1000);

        const row = document.createElement('div');
        row.className = `log-line log-${level.toLowerCase()}`;
        row.title = time.toLocaleString();

        const important = level === 'ERROR' || level === 'WARNING';

        [
            ['log-time', time.toLocaleTimeString('en-GB')],
            ['log-source', source],
            ['log-message', important ? `${level}: ${message}` : message]
        ].forEach(([className, text]) => {
            const cell = document.createElement('span');
            cell.className = className;
            cell.textContent = text;
            row.append(cell);
        });

        panel.append(row);
    });

    while (panel.childElementCount > MAX_LOG_LINES) panel.firstElementChild.remove();

    updateLogCounts();

    scrollLogToEnd();
}

// With Follow ticked the newest line is kept in view; without it the view stays
// where it is, and new lines are added below
function scrollLogToEnd() {
    if (!document.getElementById('logFollow').checked) return;

    const panel = document.getElementById('logPanel');
    panel.scrollTop = panel.scrollHeight;
}

function updateLogCounts() {
    document.querySelectorAll('.log-level').forEach(button => {
        const level = button.dataset.level.toLowerCase();
        button.querySelector('span').textContent =
            document.querySelectorAll(`#logPanel .log-${level}`).length;
    });
}

// The level buttons show and hide the lines of their level
document.querySelectorAll('.log-level').forEach(button => {
    const panel = document.getElementById('logPanel');

    const apply = () => panel.classList.toggle(
        `hide-${button.dataset.level}`, !button.classList.contains('on')
    );

    button.addEventListener('click', () => {
        button.classList.toggle('on');
        apply();
        scrollLogToEnd();
    });

    apply();
});

function clearLogs() {
    document.getElementById('logPanel').replaceChildren();
    updateLogCounts();
}


// ==========================
// SAFE POLLING 
// ==========================

let logBusy = false;
let serverLost = false;

function pageLog(level, message) {
    addLogLines([{ age: 0, level, source: 'PAGE', message }]);
}

async function safeGetLogs() {
    if (logBusy) return;
    logBusy = true;

    try {
        await getLogs();

        if (serverLost) {
            serverLost = false;
            pageLog('INFO', 'The server answers again');
        }
    } catch (err) {
        if (!serverLost) {
            serverLost = true;
            pageLog('WARNING', `No answer from the server (${err.message})`);
        }
    } finally {
        logBusy = false;
    }
}

let cycleBusy = false;

async function safeGetCycleCount() {
    if (cycleBusy) return;
    cycleBusy = true;

    try {
        await getCycleCount();
    } finally {
        cycleBusy = false;
    }
}


// ==========================
// PLOT REFRESH
// ==========================

let plotRefreshing = false;

async function refreshPlot() {
    if (plotRefreshing) return;

    plotRefreshing = true;

    try {
        const systemInfo = await getSystemInfo();
        const pulseData = await getPulseData();

        showPulses(pulseData, systemInfo.fpga_clock_freq, systemInfo.num_outputs);

    } catch (err) {
        console.error('Plot refresh failed:', err);
    } finally {
        plotRefreshing = false;
    }
}

// ==========================
// CONTROL ACTIONS
// ==========================

async function loadBitstream() {
    await apiFetch('/load_bitstream', { method: 'POST' });
    await refresh();
}

async function startPulser() {
    await apiFetch('/start', { method: 'POST' });
    await refresh();
}

async function stopPulser() {
    await apiFetch('/stop', { method: 'POST' });
    await refresh();
}

async function resetPulser() {
    await apiFetch('/reset', { method: 'POST' });
    await refresh();
}

async function clearOutputs() {
    await apiFetch('/clear_outputs', { method: 'POST' });
    await refresh();
}

async function refresh() {
    await getSystemInfo();
    await getStatus();
    await safeGetCycleCount();
    await safeGetLogs();
    await getPulseData();
    await refreshPlot();
    await refreshCycleLimitUI();
}

async function setPeriod() {

    // ---------------------------------
    // INPUTS
    // ---------------------------------

    const value = parseFloat(
        document.getElementById('periodValue').value
    );

    const unitScale = parseFloat(
        document.getElementById('periodUnit').value
    );

    // ---------------------------------
    // VALIDATION
    // ---------------------------------

    if (isNaN(value) || value <= 0) {
        return alert(
            'Enter a valid period'
        );
    }

    // ---------------------------------
    // SYSTEM INFO
    // ---------------------------------

    const clockHz = window._clockFrequencyHz;

    if (!clockHz) {
        return alert(
            'Clock frequency unavailable'
        );
    }

    // ---------------------------------
    // CONVERT TO FPGA TICKS
    // ---------------------------------

    const seconds =
        value * unitScale;

    const ticks =
        Math.round(seconds * clockHz);

    const quantizedSeconds =
        ticks / clockHz;

    // ---------------------------------
    // USER FEEDBACK
    // ---------------------------------

    const info = document.getElementById(
        'periodQuantizationInfo'
    );

    info.innerHTML = `
        FPGA Quantization:<br>

        Actual Period:
        ${(quantizedSeconds * 1e6).toFixed(3)}
        µs

        Clock Ticks:
        ${ticks.toLocaleString()}
    `;

    // ---------------------------------
    // SEND
    // ---------------------------------

    try {
        await apiFetch('/set_period', {

            method: 'POST',

            headers: {
                'Content-Type': 'application/json'
            },

            body: JSON.stringify({
                period_length_ticks: ticks
            })

        });
    } catch (err) {
        alert(`Period not set: ${err.message}`);
    }

    await refresh();
}

async function setPulse() {

    // ---------------------------------
    // INPUTS
    // ---------------------------------

    const output_idx = parseInt(
        document.getElementById('outputIdx').value
    );

    const pulse_idx = parseInt(
        document.getElementById('pulseIdx').value
    );

    const startInput = parseFloat(
        document.getElementById('startTime').value
    );

    const stopInput = parseFloat(
        document.getElementById('stopTime').value
    );

    // selected unit scale factor

    const unitScale = parseFloat(
        document.getElementById('timeUnit').value
    );

    // ---------------------------------
    // SYSTEM INFO
    // ---------------------------------

    const maxOutputs = parseInt(
        document.getElementById('numOutputs').textContent
    );

    const periodTicks = window._plotPeriodTicks;

    const clockHz = window._clockFrequencyHz;

    if (!clockHz) {
        return alert('Clock frequency unavailable');
    }

    // ---------------------------------
    // VALIDATION
    // ---------------------------------

    if (
        [
            output_idx,
            pulse_idx,
            startInput,
            stopInput
        ].some(isNaN)
    ) {
        return alert('Fill all fields correctly');
    }

    // ---------------------------------
    // CONVERT TO SECONDS
    // ---------------------------------

    const startSeconds =
        startInput * unitScale;

    const stopSeconds =
        stopInput * unitScale;

    // ---------------------------------
    // FPGA QUANTIZATION
    // ---------------------------------

    const start =
        Math.round(startSeconds * clockHz);

    const stop =
        Math.round(stopSeconds * clockHz);

    const quantizedStart =
        start / clockHz;

    const quantizedStop =
        stop / clockHz;

    // ---------------------------------
    // VALIDATION
    // ---------------------------------

    if (
        output_idx < 1 ||
        output_idx > maxOutputs
    ) {
        return alert(
            `Output must be between 1 and ${maxOutputs}`
        );
    }

    const maxPulses = window._maxPulses[output_idx - 1];

    if (
        pulse_idx < 0 ||
        pulse_idx >= maxPulses
    ) {
        return alert(
            `Pulse index for output ${output_idx} must be 0-${maxPulses - 1}`
        );
    }

    if (stop <= start) {
        return alert(
            'Stop must be greater than start'
        );
    }

    if (stop > periodTicks) {
        return alert(
            `Pulse exceeds period`
        );
    }

    // ---------------------------------
    // USER FEEDBACK
    // ---------------------------------

    const info =
        document.getElementById(
            'pulseQuantizationInfo'
        );

    info.innerHTML = `
        FPGA Quantization:<br>
        Start: ${(quantizedStart * 1e6).toFixed(3)} µs
        (${start} ticks)

        Stop: ${(quantizedStop * 1e6).toFixed(3)} µs
        (${stop} ticks)

        Width:
        ${((quantizedStop - quantizedStart) * 1e6).toFixed(3)} µs
        (${stop - start} ticks)
    `;

    // ---------------------------------
    // SEND
    // ---------------------------------

    try {
        await apiFetch('/set_pulse', {
            method: 'POST',

            headers: {
                'Content-Type': 'application/json'
            },

            body: JSON.stringify({
                output_idx,
                pulse_idx,
                start,
                stop
            })
        });
    } catch (err) {
        alert(`Pulse not set: ${err.message}`);
    }

    await refreshPlot();
}

// ==========================
// INIT
// ==========================

refresh();

setInterval(safeGetLogs, 1000);
setInterval(getStatus, 1000);
setInterval(safeGetCycleCount, 500);