// Only the small workout summaries leave this parser. The XML can be several
// gigabytes, so retain at most one unfinished tag between bounded input blocks.
const BLOCK = 128 * 1024;
const MAX_TAG = 1024 * 1024;
const MAX_FILE = 16 * 1024 ** 3;
const MAX_WORKOUTS = 50_000;
const WEEK = 7 * 86400;

const seconds = {s: 1, sec: 1, min: 60, h: 3600, hr: 3600, ms: 0.001};
const metres = {m: 1, km: 1000, cm: 0.01, mi: 1609.344, ft: 0.3048, yd: 0.9144};
const calories = {kcal: 1, Cal: 1, cal: 0.001, kJ: 1 / 4.184, J: 1 / 4184};
const bpm = {'count/min': 1, bpm: 1, 'count/s': 60};
const entities = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'"};

function invalid() {
    throw new Error('Invalid or incomplete Apple Health XML. Choose export.xml from Health.');
}

function decode(value) {
    return value.replace(/&([^&;]*);|&/g, (_, key) => {
        if (Object.hasOwn(entities, key)) return entities[key];
        if (!/^#(?:x[\da-fA-F]+|\d+)$/.test(key)) invalid();
        const n = Number(key[1] === 'x' ? '0' + key.slice(1) : key.slice(1));
        if (!(n === 9 || n === 10 || n === 13 || (n >= 32 && n <= 0xd7ff) ||
              (n >= 0xe000 && n <= 0xfffd) || (n >= 0x10000 && n <= 0x10ffff))) invalid();
        return String.fromCodePoint(n);
    });
}

// Called only on lexically complete Workout and WorkoutStatistics start tags.
function attributes(text) {
    const attrs = Object.create(null);
    for (const [, key, double, single] of text.matchAll(/([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g)) {
        if (Object.hasOwn(attrs, key)) invalid();
        attrs[key] = decode(double ?? single);
    }
    return attrs;
}

function quantity(raw, unit, factors, max) {
    if (!Object.hasOwn(factors, unit) || !/^(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw)) return;
    const value = Number(raw) * factors[unit];
    if (Number.isFinite(value) && value <= max) return value;
}

function timestamp(raw) {
    const parts = /^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(\.\d{1,6})?\s*(Z|[+-]\d\d:?\d\d)$/.exec(raw);
    if (!parts) return;
    const local = parts[1] + 'T' + parts[2];
    const calendar = new Date(local + 'Z');
    // Date.parse quietly rolls February 30 and 24:00 into the next day.
    if (!Number.isFinite(+calendar) || calendar.toISOString().slice(0, 19) !== local) return;
    const zone = parts[4].replace(/^([+-]\d\d)(\d\d)$/, '$1:$2');
    const date = new Date(local + (parts[3] || '') + zone);
    if (Number.isFinite(+date)) return date;
}

function workout(attrs) {
    const type = /^HKWorkoutActivityType([A-Za-z][A-Za-z0-9]{0,99})$/.exec(attrs.workoutActivityType);
    const start = timestamp(attrs.startDate);
    const end = timestamp(attrs.endDate);
    if (!type || !start || !end || start.getUTCFullYear() < 1900) return;
    const elapsed = (end - start) / 1000;
    const active = attrs.duration == null ? elapsed :
        quantity(attrs.duration, attrs.durationUnit, seconds, WEEK);
    if (elapsed < 1 || elapsed > WEEK || !active || active < 0.5 || active > elapsed + 1) return;
    // Copy short strings rather than retaining slices of unrelated XML blocks.
    const activity = Array.from(type[1].replace(/([a-z\d])([A-Z])/g, '$1 $2')
        .replace(/([A-Z])([A-Z][a-z])/g, '$1 $2')).join('');
    if (activity.length > 100) return;
    const result = {
        activity, started_at: start.toISOString(), ended_at: end.toISOString(),
        // Apple can round the timestamps to whole seconds independently.
        duration_s: Math.round(Math.min(active, elapsed)),
    };
    const name = attrs.sourceName?.trim();
    if (name) result.source_name = Array.from(name.slice(0, 200)).slice(0, 100).join('');
    const energy = quantity(attrs.totalEnergyBurned, attrs.totalEnergyBurnedUnit, calories, 100000);
    const distance = quantity(attrs.totalDistance, attrs.totalDistanceUnit, metres, 10000000);
    if (energy != null) result.active_kcal = energy;
    if (distance != null) result.distance_m = distance;
    return result;
}

function statistic(result, attrs) {
    // Modern per-workout totals supersede older attributes. Never add the
    // two sources together or include resting energy in the active total.
    const type = attrs.type || '';
    if (type === 'HKQuantityTypeIdentifierActiveEnergyBurned') {
        const value = quantity(attrs.sum, attrs.unit, calories, 100000);
        if (value != null) result.active_kcal = value;
    } else if (type.startsWith('HKQuantityTypeIdentifierDistance')) {
        const value = quantity(attrs.sum, attrs.unit, metres, 10000000);
        if (value != null) result.distance_m = value;
    } else if (type === 'HKQuantityTypeIdentifierHeartRate') {
        const value = quantity(attrs.average, attrs.unit, bpm, 300);
        if (value > 0) result.avg_heart_rate = value;
    }
}

// A small tokenizer for Apple's element-and-attribute format. Quoted ">" is
// data, and comments, CDATA and the internal DTD must never create workouts.
// Do not resolve entity declarations, external references or file paths.
function parser(workouts) {
    const start = /<([A-Za-z_][\w:.-]*)((?:\s+[A-Za-z_][\w:.-]*\s*=\s*(?:"[^"<]*"|'[^'<]*'))*)\s*(\/?)>/y;
    const close = /<\/([A-Za-z_][\w:.-]*)\s*>/y;
    const dtd = /<!DOCTYPE\s+HealthData\s*(?:\[[^\]]*\]\s*)?>/y;
    const stack = [];
    let buffer = '', root = false, hasDtd = false, current, skipped = 0;

    function finish() {
        if (stack.pop() === 'Workout' && stack.length === 1) {
            if (current) workouts.push(current);
            else skipped++;
            current = undefined;
        }
    }

    return function parse(text, final = false) {
        if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ufffe\uffff]/.test(text)) invalid();
        buffer += text;
        let i = 0;
        while (i < buffer.length) {
            const next = buffer.indexOf('<', i);
            if (stack.length <= 1 && buffer.slice(i, next < 0 ? undefined : next).trim()) invalid();
            if (next < 0) {
                i = buffer.length;
                break;
            }
            i = next;
            const comment = buffer.startsWith('<!--', i);
            const cdata = buffer.startsWith('<![CDATA[', i);
            if (comment || cdata || buffer.startsWith('<?', i)) {
                if (cdata && !stack.length) invalid();
                const terminator = comment ? '-->' : cdata ? ']]>' : '?>';
                const end = buffer.indexOf(terminator, i + (comment ? 4 : cdata ? 9 : 2));
                if (end < 0) break;
                i = end + terminator.length;
            } else if (buffer.startsWith('<!DOCTYPE', i)) {
                if (hasDtd || root) invalid();
                dtd.lastIndex = i;
                const declaration = dtd.exec(buffer);
                if (!declaration) break;
                if (/<!ENTITY\b|\b(?:SYSTEM|PUBLIC)\s+["']/.test(declaration[0])) invalid();
                hasDtd = true;
                i = dtd.lastIndex;
            } else if (buffer.startsWith('</', i)) {
                close.lastIndex = i;
                const match = close.exec(buffer);
                if (!match) break;
                if (match[1] !== stack.at(-1)) invalid();
                finish();
                i = close.lastIndex;
            } else {
                start.lastIndex = i;
                const match = start.exec(buffer);
                if (!match) break;
                const [, name, attrs, empty] = match;
                if (stack.length >= 64 || name.length > 256) invalid();
                if (!stack.length) {
                    if (root || name !== 'HealthData') invalid();
                    root = true;
                } else if (name === 'Workout' && stack.length === 1) {
                    if (workouts.length + skipped >= MAX_WORKOUTS) {
                        throw new Error('Health export exceeds 50,000 workouts.');
                    }
                    current = workout(attributes(attrs));
                } else if (current && name === 'WorkoutStatistics' && stack.length === 2) {
                    statistic(current, attributes(attrs));
                }
                stack.push(name);
                if (empty) finish();
                i = start.lastIndex;
            }
            if (i - next > MAX_TAG) invalid();
        }
        buffer = buffer.slice(i);
        if (buffer.length > MAX_TAG || (final && (buffer || stack.length || !root))) invalid();
        return skipped;
    };
}

export async function readAppleWorkouts(stream, onProgress = () => {}) {
    const reader = stream.getReader();
    const decoder = new TextDecoder('utf-8', {fatal: true});
    const workouts = [];
    const parse = parser(workouts);
    let bytes = 0, reported = 0, text = '';
    try {
        while (true) {
            const {done, value} = await reader.read();
            if (done) break;
            if (!(value instanceof Uint8Array)) invalid();
            if (bytes + value.length > MAX_FILE) throw new Error('Health export exceeds 16 GiB.');
            for (let i = 0; i < value.length; i += BLOCK) {
                const chunk = value.subarray(i, i + BLOCK);
                bytes += chunk.length;
                text += decoder.decode(chunk, {stream: true});
                // Coalesce very small input chunks to avoid repeatedly parsing
                // a partial declaration or quoted value one byte at a time.
                if (text.length >= BLOCK) {
                    parse(text);
                    text = '';
                }
                if (bytes - reported >= 1024 * 1024) {
                    onProgress(bytes, workouts.length);
                    reported = bytes;
                }
            }
        }
        const skipped = parse(text + decoder.decode(), true);
        onProgress(bytes, workouts.length);
        return {workouts, skipped};
    } catch (error) {
        try { await reader.cancel(); } catch { /* keep the parsing error */ }
        throw error;
    } finally {
        reader.releaseLock();
    }
}
