// Inspect the Health export off the main thread. Only workout summaries
// leave this worker, and only after the entire file has passed validation.
import {openHealthFile} from './apple-file.js';
import {readAppleWorkouts} from './apple-xml.js';

self.onmessage = async ({data: file}) => {
    try {
        let lastUpdate = 0;
        const stream = await openHealthFile(file);
        const result = await readAppleWorkouts(stream, (bytes, count) => {
            if (performance.now() - lastUpdate < 250) return;
            lastUpdate = performance.now();
            self.postMessage({bytes, count});
        });
        self.postMessage({result});
    } catch (err) {
        self.postMessage({error: err.message || 'Could not open this Health export.'});
    }
};
