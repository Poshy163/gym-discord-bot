// Quality estimates for the original time-ordered HealthKit samples. Never
// change coordinates or insert a synthetic leg across an interrupted recording.
const rad = Math.PI / 180;
const valid = p => Number.isFinite(p?.lat) && Math.abs(p.lat) <= 90 &&
    Number.isFinite(p.lon) && Math.abs(p.lon) <= 180;

export function distanceMetres(a, b) {
    // Haversine is periodic in longitude, including across the date line.
    const h = Math.sin((b.lat - a.lat) * rad / 2) ** 2 +
        Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin((b.lon - a.lon) * rad / 2) ** 2;
    return 2 * 6371008.8 * Math.asin(Math.sqrt(Math.min(1, h)));
}

export function analyzeTrack(route) {
    const breaks = new Set(), outliers = new Set();
    const n = route.length;
    const length = new Float64Array(n), jump = new Uint8Array(n), pause = new Uint8Array(n);
    let time = Date.parse(route[0]?.t);
    for (let i = 1; i < n; i++) {
        const a = route[i - 1], b = route[i];
        const next = Date.parse(b?.t), seconds = (next - time) / 1000;
        time = next;
        if (!valid(a) || !valid(b) || seconds < 0) {
            breaks.add(i);
            continue;
        }
        const metres = length[i] = distanceMetres(a, b);
        // Allow one second for timestamp rounding and generous speed for
        // descents or fast sports. Equal timestamps alone give no speed.
        const tooFast = seconds > 0 && metres > Math.max(100, 55 * (seconds + 1));
        jump[i] = tooFast || (!(seconds > 0) && metres > 1000);
        pause[i] = seconds >= 90;
        if (tooFast || (pause[i] && metres > 30)) breaks.add(i);
    }
    for (let i = 1; i + 1 < n; i++) {
        // Only an isolated trip out and back is an outlier. Keep the ends
        // of a genuine relocation, and don't guess which fix in a cluster is bad.
        if (!jump[i] || !jump[i + 1] || jump[i - 1] || jump[i + 2]) continue;
        const limit = Math.min(100, length[i] / 4, length[i + 1] / 4);
        if (distanceMetres(route[i - 1], route[i + 1]) <= limit) {
            outliers.add(i);
            breaks.add(i);
            breaks.add(i + 1);
        }
    }

    let ascent = 0, descent = 0, paired = false;
    let anchor, last, direction;
    for (let i = 0; i < n; i++) {
        const p = route[i], alt = p?.alt;
        if (!Number.isFinite(alt) || !valid(p)) {
            anchor = null;
            continue;
        }
        if (!anchor || breaks.has(i) || pause[i]) {
            anchor = p;
            last = alt;
            direction = 0;
            continue;
        }
        paired = true;
        if (distanceMetres(anchor, p) < 2) continue; // Stationary altitude drift.
        // Skip a solitary vertical spike steeper than both horizontal legs.
        const next = route[i + 1]?.alt;
        if (Number.isFinite(next) && !breaks.has(i + 1) && !pause[i + 1]) {
            const before = alt - route[i - 1].alt, after = alt - next;
            if (before * after > 0 && Math.min(Math.abs(before), Math.abs(after)) >
                Math.max(4, length[i], length[i + 1])) continue;
        }
        anchor = p;
        // Wait for a 3 m change to start or reverse a slope. Once confirmed,
        // include the full rise/fall, even when every individual step is small.
        const delta = alt - last;
        if (delta * direction <= 0 && Math.abs(delta) < 3) continue;
        if (delta > 0) ascent += delta;
        else descent -= delta;
        direction = Math.sign(delta);
        last = alt;
    }
    return {breaks, outliers, ascent: paired ? ascent : null, descent: paired ? descent : null};
}
