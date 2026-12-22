// The graph of the pulses: one row per output over one period, drawn on a canvas.
// showPulses() gives it the pulses; the rest is moving through them, as on the QCM's
// plots: the wheel moves through time, Ctrl + wheel zooms, a drag zooms to a span and a
// double-click shows the whole period. The bar under the graph is the whole period, the
// box on it the part on screen.

const OUTPUT_COLORS = ['#257de0', '#f47230', '#00b894'];
const PLOT_MARGIN = { left: 84, right: 24, top: 4, bottom: 24 };
const MIN_VIEW_TICKS = 10;
const DENSE = 4;            // px: pulses that start closer together than this become one block

const plotCanvas = document.getElementById('pulseCanvas');
const plotCtx = plotCanvas.getContext('2d');
const plotTip = document.getElementById('plotTip');

let plotRows = [];          // for each output, its pulses as played: [from, to] in seconds
let plotPeriod = 0;         // in seconds
let plotTick = 0;           // in seconds
let plotView = null;        // [from, to] in seconds; null: the whole period
let plotShown = [0, 1];     // what is on screen, on its way to the view
let plotWidth = 1;          // of the time axis, in px
let plotPointer = null;     // x of the pointer in the graph, in px
let plotDragStart = null;   // x where a drag began

const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

// ==========================
// DATA
// ==========================

// The pulses as they leave the FPGA: overlapping and touching ones joined, cut at
// the end of the period. pulses: [start, stop) in ticks, in any order.
function playedPulses(pulses, period) {
    const played = [];

    [...pulses].sort((a, b) => a[0] - b[0]).forEach(([start, stop]) => {
        stop = Math.min(stop, period);
        if (stop <= start) return;

        const last = played[played.length - 1];
        if (last && start <= last[1]) {
            last[1] = Math.max(last[1], stop);
        } else {
            played.push([start, stop]);
        }
    });

    return played;
}

// pulseData: { 0: [[0, period]], output: [[start, stop], ...] } in ticks. New pulses are
// shown at the zoom the graph has; a new period, as a whole.
function showPulses(pulseData, clockHz, numOutputs) {
    const periodTicks = pulseData[0][0][1];

    plotRows = Array.from({ length: numOutputs }, (_, i) =>
        playedPulses(pulseData[i + 1] ?? [], periodTicks)
            .map(([start, stop]) => [start / clockHz, stop / clockHz]));
    plotTick = 1 / clockHz;

    if (plotPeriod !== periodTicks / clockHz) {
        plotPeriod = periodTicks / clockHz;
        plotView = null;
        plotShown = viewRange();
    }

    updateTimeBar();
    requestDraw();
}

// The index of the first pulse that ends after a time
function firstPulseAfter(pulses, time) {
    let low = 0;
    let high = pulses.length;

    while (low < high) {
        const middle = (low + high) >> 1;
        if (pulses[middle][1] > time) high = middle;
        else low = middle + 1;
    }

    return low;
}

// ==========================
// VIEW
// ==========================

function viewRange() {
    return plotView ?? [0, plotPeriod];
}

function limitWidth(width) {
    return Math.min(Math.max(width, MIN_VIEW_TICKS * plotTick), plotPeriod);
}

// Show from..to, moved and widened where needed to lie within the period. The graph
// glides there, or jumps when it has to keep up with a drag.
function setView(from, to, glide = true) {
    const width = limitWidth(to - from);
    const start = clamp(from, 0, plotPeriod - width);

    plotView = width < plotPeriod ? [start, start + width] : null;
    if (!glide) plotShown = viewRange();

    updateTimeBar();
    requestDraw();
}

function showWholePeriod() {
    setView(0, plotPeriod);
}

// Move by a fraction of the width on screen (negative: back in time)
function panView(fraction) {
    const [from, to] = viewRange();
    const step = fraction * (to - from);
    setView(from + step, to + step);
}

// Zoom by a factor (above 1: out); the time at `fraction` of the width stays in place
function zoomView(fraction, factor) {
    const [from, to] = viewRange();
    const width = limitWidth((to - from) * factor);
    const start = from + fraction * (to - from - width);
    setView(start, start + width);
}

function updateTimeBar() {
    const [from, to] = viewRange();
    const thumb = document.getElementById('timeThumb');

    thumb.style.left = `${100 * from / plotPeriod}%`;
    thumb.style.width = `${100 * (to - from) / plotPeriod}%`;

    document.getElementById('timeRange').textContent =
        `${shortTime(from)} – ${shortTime(to)}  (${shortTime(to - from)})`;

    // Seeing everything, there is nothing to scroll
    document.getElementById('plotPanel').classList.toggle('whole', plotView === null);
}

// ==========================
// DRAWING
// ==========================

let drawPending = false;
let drawAsked = 0;

function requestDraw() {
    if (drawPending) return;
    drawPending = true;
    drawAsked = performance.now();
    requestAnimationFrame(drawNext);
}

// Go a part of the way to the view, draw, and come back until it is there
function drawNext(now) {
    drawPending = false;

    const goal = viewRange();
    const near = (goal[1] - goal[0]) / 4000;
    const part = 1 - Math.exp(-Math.max(now - drawAsked, 0) / 50);

    plotShown = plotShown.every((time, i) => Math.abs(goal[i] - time) < near)
        || matchMedia('(prefers-reduced-motion: reduce)').matches
        ? goal
        : plotShown.map((time, i) => time + part * (goal[i] - time));

    drawPlot();
    if (plotShown !== goal) requestDraw();
}

// A time without trailing zeros: 45 µs, 3.75 µs
function shortTime(seconds) {
    return formatTime(seconds).replace(/\.?0+ /, ' ');
}

// A time on an axis with this step, all in the unit of the last one
function axisTime(time, step, last) {
    if (time === 0) return '0';

    const [scale, unit] = [[1, 's'], [1e-3, 'ms'], [1e-6, 'µs']].find(([s]) => last >= s) ?? [1e-9, 'ns'];
    const decimals = Math.max(0, Math.ceil(-Math.log10(step / scale) - 1e-9));
    return `${(time / scale).toFixed(decimals)} ${unit}`;
}

// The first of 1, 2, 5, 10, 20, ... at or above a value
function roundStep(value) {
    const power = 10 ** Math.floor(Math.log10(value));
    return power * [1, 2, 5, 10].find(m => m * power >= value * 0.999);
}

// The time on screen at an x, and the other way around (held just off the edges, as
// a canvas cannot draw to coordinates that are very far away)
function timeAtX(x) {
    const [from, to] = plotShown;
    return from + (x - PLOT_MARGIN.left) / plotWidth * (to - from);
}

function xAtTime(time) {
    const [from, to] = plotShown;
    return PLOT_MARGIN.left + clamp((time - from) / (to - from) * plotWidth, -10, plotWidth + 10);
}

function drawPlot() {
    const ctx = plotCtx;
    const width = plotCanvas.clientWidth;
    const height = plotCanvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;

    if (!width || !height || !plotPeriod) return;

    plotWidth = width - PLOT_MARGIN.left - PLOT_MARGIN.right;

    // Setting the size also clears the canvas
    plotCanvas.width = Math.round(width * ratio);
    plotCanvas.height = Math.round(height * ratio);
    ctx.scale(ratio, ratio);
    ctx.textBaseline = 'middle';

    const { left, right, top, bottom } = PLOT_MARGIN;
    const rowHeight = (height - top - bottom) / plotRows.length;
    const pulseHeight = Math.min(rowHeight * 0.6, 48);

    // Time axis
    const [from, to] = plotShown;
    const step = roundStep((to - from) / Math.max(plotWidth / 110, 1));

    ctx.font = '11px Arial, sans-serif';
    ctx.textAlign = 'center';
    for (let n = Math.ceil(from / step - 1e-6); n * step <= to * (1 + 1e-9); n++) {
        const x = Math.round(xAtTime(n * step)) + 0.5;
        ctx.fillStyle = '#ebebeb';
        ctx.fillRect(x - 0.5, top, 1, height - top - bottom);
        ctx.fillStyle = '#777';
        ctx.fillText(axisTime(n * step, step, to), x, height - bottom / 2 + 2);
    }

    // The outputs, the first at the bottom
    plotRows.forEach((pulses, i) => {
        const middle = height - bottom - (i + 0.5) * rowHeight;
        const color = OUTPUT_COLORS[i % OUTPUT_COLORS.length];

        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.roundRect(2, middle - 7, 3, 14, 1.5);
        ctx.fill();

        ctx.fillStyle = '#333';
        ctx.font = '12px Arial, sans-serif';
        ctx.textAlign = 'left';
        ctx.fillText(`Output ${i + 1}`, 13, middle);

        ctx.save();
        ctx.beginPath();
        ctx.rect(left, 0, width - left - right, height);
        ctx.clip();
        drawPulses(ctx, pulses, color, middle - pulseHeight / 2, middle + pulseHeight / 2);
        ctx.restore();
    });

    // The span being selected, or else the time under the pointer
    if (plotDragStart !== null) {
        const x = Math.min(plotDragStart, plotPointer);
        ctx.fillStyle = 'rgba(37, 125, 224, 0.12)';
        ctx.fillRect(x, top, Math.abs(plotPointer - plotDragStart), height - top - bottom);
    } else if (plotPointer !== null) {
        ctx.fillStyle = '#999';
        ctx.fillRect(Math.round(plotPointer), top, 1, height - top - bottom);
    }

    updateTip();
}

// One output: its line, filled where it is high, with the durations that fit
function drawPulses(ctx, pulses, color, high, low) {
    const [from, to] = plotShown;

    // The pulses on screen. Those too close together to tell apart become one block.
    const blocks = [];
    for (let i = firstPulseAfter(pulses, from); i < pulses.length && pulses[i][0] < to; i++) {
        const [start, stop] = pulses[i];
        const x = xAtTime(start);
        const end = Math.max(xAtTime(stop), x + 1);
        const last = blocks[blocks.length - 1];

        if (last && x - last.lastX < DENSE && end - x < DENSE) {
            Object.assign(last, { end, stop, lastX: x, count: last.count + 1 });
        } else {
            blocks.push({ x, end, start, stop, lastX: x, count: 1 });
        }
    }

    ctx.fillStyle = color;
    blocks.forEach(({ x, end, count }) => {
        ctx.globalAlpha = count === 1 ? 0.18 : end - x < 3 ? 1 : 0.45;
        ctx.fillRect(x, high, end - x, low - high);
    });
    ctx.globalAlpha = 1;

    // The line
    ctx.beginPath();
    ctx.moveTo(xAtTime(from) - 10, low);
    blocks.forEach(({ x, end, count }) => {
        ctx.lineTo(x, low);
        if (count > 1) {
            ctx.moveTo(end, low);
        } else {
            ctx.lineTo(x, high);
            ctx.lineTo(end, high);
            ctx.lineTo(end, low);
        }
    });
    ctx.lineTo(xAtTime(to) + 10, low);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = 'round';
    ctx.stroke();

    // The durations: dark in the pulses, light in between
    ctx.font = '11px Arial, sans-serif';
    ctx.textAlign = 'center';

    const label = (text, x, end, ink) => {
        x = Math.max(x, PLOT_MARGIN.left);
        end = Math.min(end, PLOT_MARGIN.left + plotWidth);
        if (ctx.measureText(text).width + 10 > end - x) return;
        ctx.fillStyle = ink;
        ctx.fillText(text, (x + end) / 2, (high + low) / 2);
    };

    let previous = pulses[firstPulseAfter(pulses, from) - 1]?.[1] ?? 0;
    blocks.forEach(({ x, end, start, stop, count }) => {
        if (start > previous) label(shortTime(start - previous), xAtTime(previous), x, '#8a8a8a');
        label(count > 1 ? `${count.toLocaleString('en-US')} pulses` : shortTime(stop - start), x, end, '#222');
        previous = stop;
    });

    const next = pulses[firstPulseAfter(pulses, previous)]?.[0] ?? plotPeriod;
    if (next > previous) label(shortTime(next - previous), xAtTime(previous), xAtTime(next), '#8a8a8a');
}

// ==========================
// POINTER
// ==========================

// What every output does at the time under the pointer, and for how long
function updateTip() {
    plotTip.hidden = plotPointer === null || plotDragStart !== null;
    if (plotTip.hidden) return;

    const [from, to] = plotShown;
    const time = timeAtX(plotPointer);

    const line = (color, ...texts) => {
        const row = document.createElement('div');
        texts.forEach(text => {
            const cell = document.createElement('span');
            cell.textContent = text;
            row.append(cell);
        });
        if (color) row.style.setProperty('--key', color);
        return row;
    };

    const lines = plotRows.map((pulses, i) => {
        const n = firstPulseAfter(pulses, time);
        const [start, stop] = pulses[n] ?? [plotPeriod, plotPeriod];
        const isHigh = start <= time;
        const duration = isHigh ? stop - start : start - (pulses[n - 1]?.[1] ?? 0);

        return line(OUTPUT_COLORS[i % OUTPUT_COLORS.length],
            `Output ${i + 1}`, isHigh ? 'high' : 'low', shortTime(duration));
    });

    plotTip.replaceChildren(line(null, axisTime(time, roundStep((to - from) / 1000), to)), ...lines.reverse());

    // Beside the pointer, on the side where there is room
    const fits = plotPointer + 14 + plotTip.offsetWidth < plotCanvas.clientWidth;
    plotTip.style.left = `${fits ? plotPointer + 14 : plotPointer - 14 - plotTip.offsetWidth}px`;
}

function pointerX(event) {
    const x = event.clientX - plotCanvas.getBoundingClientRect().left;
    return clamp(x, PLOT_MARGIN.left, PLOT_MARGIN.left + plotWidth);
}

plotCanvas.addEventListener('pointermove', event => {
    plotPointer = pointerX(event);
    requestDraw();
});

plotCanvas.addEventListener('pointerleave', () => {
    plotPointer = null;
    requestDraw();
});

plotCanvas.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    plotPointer = plotDragStart = pointerX(event);
    plotCanvas.setPointerCapture(event.pointerId);
});

plotCanvas.addEventListener('pointerup', event => {
    if (plotDragStart === null) return;

    const [a, b] = [plotDragStart, pointerX(event)].sort((p, q) => p - q);
    plotDragStart = null;

    if (b - a > 4) setView(timeAtX(a), timeAtX(b));
    else requestDraw();
});

plotCanvas.addEventListener('pointercancel', () => {
    plotDragStart = plotPointer = null;
    requestDraw();
});

plotCanvas.addEventListener('dblclick', showWholePeriod);

// Up goes back in time, sideways moves too. A touchpad pinch arrives as Ctrl + wheel.
plotCanvas.addEventListener('wheel', event => {
    event.preventDefault();

    const unit = [1, 33, 400][event.deltaMode];     // pixels, lines or pages
    const dx = event.deltaX * unit;
    const dy = event.deltaY * unit;

    if (event.ctrlKey) {
        zoomView((pointerX(event) - PLOT_MARGIN.left) / plotWidth, Math.exp(dy * 0.0015));
    } else {
        panView((Math.abs(dx) > Math.abs(dy) ? dx : dy) / 1000);    // a notch of 100: a tenth
    }
}, { passive: false });

// The time bar: drag the box to move; a press beside it first centres it there
{
    const track = document.getElementById('timeTrack');
    let grab = null;    // where on the box it was taken, in seconds from its start

    const timeAt = event => {
        const box = track.getBoundingClientRect();
        return (event.clientX - box.left) / box.width * plotPeriod;
    };

    track.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;

        const [from, to] = viewRange();
        const time = timeAt(event);

        if (event.target === track) setView(time - (to - from) / 2, time + (to - from) / 2);

        grab = time - viewRange()[0];
        track.setPointerCapture(event.pointerId);
    });

    track.addEventListener('pointermove', event => {
        if (grab === null) return;

        const [from, to] = viewRange();
        const start = timeAt(event) - grab;
        setView(start, start + to - from, false);
    });

    ['pointerup', 'pointercancel'].forEach(type => track.addEventListener(type, () => { grab = null; }));
}

new ResizeObserver(requestDraw).observe(plotCanvas);
