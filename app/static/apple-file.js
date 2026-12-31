// Only the selected export.xml is expanded. All offsets refer to the local
// File, including in a worker over plain HTTP. No archive contents are uploaded.
const XML_LIMIT = 16 * 1024 ** 3;
const DIRECTORY_PAGE = 256 * 1024; // Larger than the largest possible central record.
const MAX_32 = 0xffffffff;
const decoder = new TextDecoder();

function check(ok) {
    if (!ok) throw new Error('The Apple Health ZIP is corrupt or incomplete. Export it again.');
}

function checkSize(size) {
    if (!size) throw new Error('The Apple Health export.xml is empty.');
    if (size > XML_LIMIT) throw new Error('The Apple Health XML exceeds the 16 GiB import limit.');
}

async function read(file, offset, length) {
    check(offset >= 0 && length >= 0 && offset <= file.size - length);
    const bytes = await file.slice(offset, offset + length).arrayBuffer();
    check(bytes.byteLength === length);
    return new DataView(bytes);
}

const u16 = (view, i) => view.getUint16(i, true);
const u32 = (view, i) => view.getUint32(i, true);
function u64(view, i) {
    const n = u32(view, i) + u32(view, i + 4) * 2 ** 32;
    check(Number.isSafeInteger(n));
    return n;
}

async function directory(file) {
    // The end record is 22 bytes plus an optional comment of up to 65535 bytes.
    const start = Math.max(0, file.size - (22 + 0xffff));
    const tail = await read(file, start, file.size - start);
    let i = tail.byteLength - 22;
    while (i >= 0 && (u32(tail, i) !== 0x06054b50 ||
            i + 22 + u16(tail, i + 20) !== tail.byteLength)) i--;
    check(i >= 0);
    // An export is a single file. Split archives require additional volumes.
    check(u16(tail, i + 4) === 0 && u16(tail, i + 6) === 0);
    let count = u16(tail, i + 10);
    check(count === u16(tail, i + 8));
    let length = u32(tail, i + 12);
    let offset = u32(tail, i + 16);
    let end = start + i;
    if (end >= 20) {
        const locator = await read(file, end - 20, 20);
        if (u32(locator, 0) === 0x07064b50) {
            check(u32(locator, 4) === 0 && u32(locator, 16) === 1);
            const position = u64(locator, 8);
            const record = await read(file, position, 56);
            check(u32(record, 0) === 0x06064b50 && u64(record, 4) >= 44 &&
                position + 12 + u64(record, 4) === end - 20);
            check(u32(record, 16) === 0 && u32(record, 20) === 0);
            count = u64(record, 32);
            check(count === u64(record, 24));
            length = u64(record, 40);
            offset = u64(record, 48);
            end = position;
        }
    }
    check(offset === end - length && count <= Math.floor(length / 46));
    if (length > 256 * 1024 ** 2 || count > 1_000_000) {
        throw new Error('Too many files in this ZIP. Extract export.xml and select it directly.');
    }
    return {offset, end, count};
}

// ZIP64 stores only fields whose normal header slots have overflowed, in this
// order. An XML of just a few MB can still be at a 64-bit offset in a large ZIP.
function sizes(view, start, length, size, packed, offset = 0) {
    if (size !== MAX_32 && packed !== MAX_32 && offset !== MAX_32) return {size, packed, offset};
    const end = start + length;
    for (let i = start; i + 4 <= end;) {
        const tag = u16(view, i);
        const next = i + 4 + u16(view, i + 2);
        check(next <= end);
        if (tag === 1) {
            let p = i + 4;
            function expand(n) {
                if (n !== MAX_32) return n;
                check(p + 8 <= next);
                p += 8;
                return u64(view, p - 8);
            }
            return {size: expand(size), packed: expand(packed), offset: expand(offset)};
        }
        i = next;
    }
    check(false);
}

async function findExport(file, dir) {
    let entry;
    let count = 0;
    for (let cursor = dir.offset; cursor < dir.end;) {
        const page = await read(file, cursor, Math.min(DIRECTORY_PAGE, dir.end - cursor));
        let i = 0;
        while (i + 46 <= page.byteLength) {
            check(u32(page, i) === 0x02014b50);
            const nameLength = u16(page, i + 28);
            const extraLength = u16(page, i + 30);
            const extra = i + 46 + nameLength;
            const next = extra + extraLength + u16(page, i + 32);
            if (next > page.byteLength) break; // Re-read this record on the next page.
            check(++count <= dir.count);
            const name = decoder.decode(new Uint8Array(page.buffer, i + 46, nameLength));
            // The enclosing folder name varies by language. Never select the
            // CDA document, route files or a macOS resource fork.
            if (/^(?:(?!__MACOSX\/|\.{1,2}\/)[^/\\\0]+\/)?export\.xml$/i.test(name)) {
                if (entry) throw new Error('Multiple export.xml files found. Select one XML file.');
                check(u16(page, i + 34) === 0);
                entry = {
                    name, flags: u16(page, i + 8), method: u16(page, i + 10),
                    crc: u32(page, i + 16),
                    ...sizes(page, extra, extraLength, u32(page, i + 24),
                        u32(page, i + 20), u32(page, i + 42)),
                };
            }
            i = next;
        }
        check(i > 0);
        cursor += i;
    }
    check(count === dir.count);
    if (!entry) throw new Error('No export.xml found. Choose the original Apple Health ZIP.');
    return entry;
}

async function xmlSlice(file, entry, end) {
    const {offset, packed, size, method, flags, crc} = entry;
    if (flags & 0x2041) throw new Error('Encrypted ZIP files cannot be imported. Select export.xml.');
    if (method !== 0 && method !== 8) {
        throw new Error('Unsupported ZIP compression. Extract export.xml and select it directly.');
    }
    checkSize(size);
    check(packed > 0 && packed <= XML_LIMIT && (method !== 0 || packed === size));
    const header = await read(file, offset, 30);
    check(u32(header, 0) === 0x04034b50 && u16(header, 6) === flags && u16(header, 8) === method);
    const nameLength = u16(header, 26);
    const extraLength = u16(header, 28);
    const begin = offset + 30 + nameLength + extraLength;
    check(begin <= end - packed);
    const fields = await read(file, offset + 30, nameLength + extraLength);
    check(decoder.decode(new Uint8Array(fields.buffer, 0, nameLength)) === entry.name);
    // Bit 3 means the writer didn't know sizes yet. Use the completed directory
    // values and exclude the trailing data descriptor from the deflate stream.
    if (flags & 8) {
        const p = begin + packed;
        const trailer = await read(file, p, Math.min(24, end - p));
        // Both the signature and 64-bit sizes are optional. Some writers
        // reserve ZIP64 space even when the final file fits into 32 bits.
        const matches = i => trailer.byteLength >= i + 12 && u32(trailer, i) === crc && (
            (u32(trailer, i + 4) === packed && u32(trailer, i + 8) === size) ||
            (trailer.byteLength >= i + 20 &&
                u64(trailer, i + 4) === packed && u64(trailer, i + 12) === size)
        );
        check((trailer.byteLength >= 4 && u32(trailer, 0) === 0x08074b50 && matches(4)) ||
            matches(0));
    } else {
        const local = sizes(fields, nameLength, extraLength, u32(header, 22), u32(header, 18));
        check(local.packed === packed && local.size === size && u32(header, 14) === crc);
    }
    return file.slice(begin, begin + packed);
}

// Raw DEFLATE has no built-in checksum. Validate the ZIP checksum incrementally
// for both methods, including while streaming a multi-GB document.
const crcTable = Uint32Array.from({length: 256}, (_, n) => {
    for (let i = 0; i < 8; i++) n = (n >>> 1) ^ ((n & 1) ? 0xedb88320 : 0);
    return n;
});

function verify(entry) {
    let total = 0, crc = MAX_32;
    return new TransformStream({
        transform(chunk, controller) {
            total += chunk.byteLength;
            check(total <= entry.size);
            for (let i = 0; i < chunk.length; i++) {
                crc = crcTable[(crc ^ chunk[i]) & 255] ^ (crc >>> 8);
            }
            controller.enqueue(chunk);
        },
        flush() {
            check(total === entry.size && ((crc ^ MAX_32) >>> 0) === entry.crc);
        },
    });
}

/** Return a stream of XML bytes. Consume to EOF before accepting a ZIP import. */
export async function openHealthFile(file) {
    const name = file?.name || '';
    if (/^export_cda\.xml$/i.test(name)) throw new Error('Select export.xml instead of export_cda.xml.');
    if (/\.xml$/i.test(name)) {
        checkSize(file.size);
        return file.stream();
    }
    if (!/\.zip$/i.test(name)) throw new Error('Choose an Apple Health ZIP or export.xml.');
    check(Number.isSafeInteger(file.size));
    const dir = await directory(file);
    const entry = await findExport(file, dir);
    const source = await xmlSlice(file, entry, dir.offset);
    let stream = source.stream();
    if (entry.method === 8) {
        let inflater;
        try {
            inflater = new DecompressionStream('deflate-raw');
        } catch {
            throw new Error('This browser cannot expand the ZIP. Extract and select export.xml.');
        }
        // A highly compressible health log can expand hundreds of times over.
        // Bound the input to each native inflate call so the consumer can
        // apply backpressure between calls, even for large browser file chunks.
        stream = stream.pipeThrough(new TransformStream({
            transform(chunk, controller) {
                const block = 16 * 1024;
                for (let i = 0; i < chunk.length; i += block) {
                    controller.enqueue(chunk.subarray(i, i + block));
                }
            },
        })).pipeThrough(inflater);
    }
    return stream.pipeThrough(verify(entry));
}
