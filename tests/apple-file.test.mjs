import assert from 'node:assert/strict';
import test from 'node:test';
import {crc32, deflateRawSync} from 'node:zlib';

import {openHealthFile} from '../app/static/apple-file.js';

const xml = Buffer.from('<HealthData><Workout name="Vélo 🚲"/></HealthData>');
const name = 'apple_health_export/export.xml';
const max32 = 0xffffffff;
const bytes = n => Buffer.alloc(n);
const asFile = data => new File([data], 'Health.zip');

// Construct the ZIP framing locally so the tests can vary ZIP64 fields, data
// descriptors, byte offsets and broken headers independently of the reader.
function archive(entries, {zip64 = false, base = 0, comment = ''} = {}) {
    const local = [], directory = [];
    let offset = base;
    for (const item of entries) {
        const filename = Buffer.from(item.name ?? name);
        const data = item.data ?? xml;
        const method = item.method ?? 8;
        const compressed = item.compressed ?? (method === 8 ? deflateRawSync(data) : data);
        const size = item.size ?? data.length;
        const packed = compressed.length;
        const crc = item.crc ?? crc32(data);
        const flags = 0x800 | (item.descriptor ? 8 : 0) | (item.encrypted ? 1 : 0);
        const extended = zip64 && !item.offsetOnly;
        function extra(values) {
            if (!values.length) return bytes(0);
            const buf = bytes(4 + 8 * values.length);
            buf.writeUInt16LE(1, 0);
            buf.writeUInt16LE(values.length * 8, 2);
            values.forEach((n, i) => buf.writeBigUInt64LE(BigInt(n), 4 + 8 * i));
            return buf;
        }
        const fields = extended ? [size, packed] : [];
        const lx = extra(fields);
        const header = bytes(30);
        header.writeUInt32LE(0x04034b50, 0);
        header.writeUInt16LE(zip64 ? 45 : 20, 4);
        header.writeUInt16LE(flags, 6);
        header.writeUInt16LE(method, 8);
        if (!item.descriptor) {
            header.writeUInt32LE(crc, 14);
            header.writeUInt32LE(extended ? max32 : packed, 18);
            header.writeUInt32LE(extended ? max32 : size, 22);
        }
        header.writeUInt16LE(filename.length, 26);
        header.writeUInt16LE(lx.length, 28);
        let descriptor = bytes(item.descriptor ? (zip64 ? 24 : 16) : 0);
        if (item.descriptor) {
            descriptor.writeUInt32LE(0x08074b50);
            descriptor.writeUInt32LE(crc, 4);
            if (zip64) {
                descriptor.writeBigUInt64LE(BigInt(packed), 8);
                descriptor.writeBigUInt64LE(BigInt(size), 16);
            } else {
                descriptor.writeUInt32LE(packed, 8);
                descriptor.writeUInt32LE(size, 12);
            }
            if (item.descriptor === 'unsigned') descriptor = descriptor.subarray(4);
        }
        local.push(header, filename, lx, compressed, descriptor);
        const cx = extra(zip64 ? [...fields, offset] : []);
        const record = bytes(46);
        record.writeUInt32LE(0x02014b50, 0);
        record.writeUInt16LE(zip64 ? 45 : 20, 6);
        record.writeUInt16LE(flags, 8);
        record.writeUInt16LE(method, 10);
        record.writeUInt32LE(crc, 16);
        record.writeUInt32LE(extended ? max32 : packed, 20);
        record.writeUInt32LE(extended ? max32 : size, 24);
        record.writeUInt16LE(filename.length, 28);
        record.writeUInt16LE(cx.length, 30);
        record.writeUInt32LE(zip64 ? max32 : offset, 42);
        directory.push(record, filename, cx);
        offset += header.length + filename.length + lx.length + packed + descriptor.length;
    }
    const length = directory.reduce((n, record) => n + record.length, 0);
    const end = bytes(22);
    end.writeUInt32LE(0x06054b50);
    end.writeUInt16LE(zip64 ? 0xffff : entries.length, 8);
    end.writeUInt16LE(zip64 ? 0xffff : entries.length, 10);
    end.writeUInt32LE(zip64 ? max32 : length, 12);
    end.writeUInt32LE(zip64 ? max32 : offset, 16);
    end.writeUInt16LE(Buffer.byteLength(comment), 20);
    if (zip64) {
        const record = bytes(56), locator = bytes(20);
        record.writeUInt32LE(0x06064b50);
        record.writeBigUInt64LE(44n, 4);
        record.writeBigUInt64LE(BigInt(entries.length), 24);
        record.writeBigUInt64LE(BigInt(entries.length), 32);
        record.writeBigUInt64LE(BigInt(length), 40);
        record.writeBigUInt64LE(BigInt(offset), 48);
        locator.writeUInt32LE(0x07064b50);
        locator.writeBigUInt64LE(BigInt(offset + length), 8);
        locator.writeUInt32LE(1, 16);
        directory.push(record, locator);
    }
    return Buffer.concat([...local, ...directory, end, Buffer.from(comment)]);
}

async function content(file) {
    const stream = await openHealthFile(file);
    assert.ok(stream instanceof ReadableStream);
    return Buffer.from(await new Response(stream).arrayBuffer());
}

test('raw XML streams directly, without file-wide reads or a ZIP decoder', async () => {
    const direct = new File([xml], 'export.xml');
    assert.deepEqual(await content(direct), xml);
    const stream = direct.stream();
    assert.equal(await openHealthFile({
        name: 'renamed.XML', size: 5 * 1024 ** 3, stream: () => stream,
    }), stream);
    await assert.rejects(openHealthFile(new File([xml], 'export_cda.xml')), /export_cda/);
    await assert.rejects(openHealthFile(new File([], 'export.xml')), /empty/);
    await assert.rejects(openHealthFile({name: 'export.xml', size: 17 * 1024 ** 3}), /limit/);
    await assert.rejects(openHealthFile(new File([xml], 'workouts.gpx')), /ZIP/);
});

test('finds only the Health export among other standard archive entries', async () => {
    const zip = archive([
        {name: 'apple_health_export/export_cda.xml', data: Buffer.from('CDA')},
        {name: '__MACOSX/export.xml', data: Buffer.from('resource fork')},
        {name: 'apple_health_export/workout-routes/route.gpx'},
        {descriptor: true},
        {name: 'apple_health_export/electrocardiograms/ecg.csv'},
    ], {comment: 'x'.repeat(65535)});
    assert.deepEqual(await content(asFile(zip)), xml);
});

test('stored and deflated entries work with translated folders and ZIP64 descriptors', async () => {
    for (const method of [0, 8]) {
        for (const zip64 of [true, false]) {
            for (const descriptor of [true, false, 'unsigned']) {
                const zip = archive([{name: '健康データ/export.xml', method, descriptor}], {zip64});
                assert.deepEqual(await content(asFile(zip)), xml);
            }
        }
    }
});

test('processes a compressed stream spanning many input and output chunks', async () => {
    const records = Array.from({length: 50_000}, (_, i) => '<Record value="' + i + '"/>');
    const data = Buffer.from('<HealthData>' + records.join('') + '</HealthData>');
    const zip = archive([{data, descriptor: true}]);
    assert.ok(zip.length > 65536);
    assert.deepEqual(await content(asFile(zip)), data);
    zip[zip.indexOf(Buffer.from([0x50, 0x4b, 0x07, 0x08])) + 4] ^= 1;
    await assert.rejects(openHealthFile(asFile(zip)), /corrupt/);
});

test('pages across large directories and uses safe offsets above 4 GiB', async () => {
    const base = 5 * 1024 ** 3;
    const entries = Array.from({length: 3700}, (_, i) =>
        ({name: 'workout-routes/route-' + i + '.gpx', data: bytes(0), method: 0}));
    const data = archive([...entries, {offsetOnly: true}], {zip64: true, base});
    const file = {
        name: 'big.ZIP', size: data.length + base,
        slice(start, end) {
            assert.ok(start >= base && end <= this.size);
            assert.ok(end - start <= 256 * 1024);
            return new Blob([data.subarray(start - base, end - base)]);
        },
    };
    assert.deepEqual(await content(file), xml);
});

test('rejects missing, ambiguous, encrypted or unsupported exports', async () => {
    for (const path of ['export_cda.xml', 'apple_health_export/export_cda.xml', '../export.xml']) {
        await assert.rejects(openHealthFile(asFile(archive([{name: path}]))), /No export/);
    }
    await assert.rejects(openHealthFile(asFile(archive([{}, {name: 'export.xml'}]))), /Multiple/);
    await assert.rejects(openHealthFile(asFile(archive([{encrypted: true}]))), /Encrypted/);
    await assert.rejects(openHealthFile(asFile(archive([{method: 12}]))), /Unsupported/);
    await assert.rejects(openHealthFile(asFile(archive([{size: 17 * 1024 ** 3}], {zip64: true}))), /limit/);
});

test('rejects truncated directories, inconsistent local headers and invalid ZIP64 pointers', async () => {
    const data = archive([{}]);
    await assert.rejects(openHealthFile(asFile(data.subarray(0, -5))), /corrupt/);
    await assert.rejects(openHealthFile(asFile(bytes(4))), /corrupt/);
    data[30] ^= 1;
    await assert.rejects(openHealthFile(asFile(data)), /corrupt/);
    const zip64 = archive([{}], {zip64: true});
    zip64.writeBigUInt64LE(2n ** 60n, zip64.length - 22 - 20 + 8);
    await assert.rejects(openHealthFile(asFile(zip64)), /corrupt/);
});

test('verifies streamed size and checksum and rejects broken deflate payloads', async () => {
    for (const method of [0, 8]) {
        await assert.rejects(content(asFile(archive([{method, crc: 42}]))), /corrupt/);
    }
    await assert.rejects(content(asFile(archive([{size: xml.length + 1}]))), /corrupt/);
    await assert.rejects(content(asFile(archive([{size: 5}]))), /corrupt/);
    await assert.rejects(content(asFile(archive([{compressed: deflateRawSync(xml).subarray(0, -4)}]))));
});
