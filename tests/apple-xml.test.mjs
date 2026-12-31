import assert from 'node:assert/strict';
import test from 'node:test';

import {readAppleWorkouts} from '../app/static/apple-xml.js';

const block = 128 * 1024;
const attrs = 'workoutActivityType="HKWorkoutActivityTypeTraditionalStrengthTraining" ' +
    'startDate="2024-07-01 19:30:00 +0930" endDate="2024-07-01 20:30:00 +0930"';
const item = '<Workout ' + attrs + '/>';
const health = body => '<HealthData>' + body + '</HealthData>';

function stream(xml, step = Infinity) {
    const bytes = Buffer.from(xml);
    let offset = 0;
    return new ReadableStream({
        pull(controller) {
            if (offset >= bytes.length) return controller.close();
            controller.enqueue(bytes.subarray(offset, offset + step));
            offset += step;
        }
    });
}

test('reads modern Apple statistics and active time, ignoring health records, paths and metadata', async () => {
    const xml = `﻿<?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE HealthData [
            <!-- HealthKit Export Version: 12 -->
            <!ELEMENT HealthData (ExportDate,Me,Record*,Workout*)>
            <!ATTLIST HealthData locale CDATA #REQUIRED>
            <!ELEMENT Workout (WorkoutStatistics*, WorkoutRoute*)>
        ]>
        <HealthData locale="en_AU">
          <ExportDate value="2024-07-02 12:00:00 +0930"/>
          <Me HKCharacteristicTypeIdentifierDateOfBirth="1970-01-01"/>
          <Record type="HKQuantityTypeIdentifierBodyMass" value="81" unit="kg">
            <MetadataEntry key="note" value="&lt;Workout/&gt;"/>
            ${item}
          </Record>
          <!-- ${item} -->
          <![CDATA[${item}]]>
          <Workout ${attrs} duration="17.5" durationUnit="min"
                   sourceName="Vélo 🚲 &amp; &#x41;&#66; &quot;>3&quot;"
                   totalEnergyBurned="999" totalEnergyBurnedUnit="kcal"
                   totalDistance="999" totalDistanceUnit="m">
            <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="418.4" unit="kJ"/>
            <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="1.2" unit="km"/>
            <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="127.5" maximum="175" unit="count/min"></WorkoutStatistics>
            <WorkoutStatistics type="HKQuantityTypeIdentifierBasalEnergyBurned" sum="15" unit="kcal"/>
            <WorkoutRoute><FileReference path="/private/route.gpx"/></WorkoutRoute>
            <MetadataEntry key="secret" value="hidden"/>
          </Workout>
        </HealthData>`;
    const progress = [];
    const result = await readAppleWorkouts(stream(xml, 1), (...args) => progress.push(args));
    assert.equal(result.skipped, 0);
    assert.equal(result.workouts.length, 1);
    const {active_kcal, ...summary} = result.workouts[0];
    assert.ok(Math.abs(active_kcal - 100) < 1e-8);
    assert.deepEqual(summary, {
        activity: 'Traditional Strength Training', started_at: '2024-07-01T10:00:00.000Z',
        ended_at: '2024-07-01T11:00:00.000Z', duration_s: 1050,
        source_name: 'Vélo 🚲 & AB ">3"', distance_m: 1200, avg_heart_rate: 127.5,
    });
    assert.deepEqual(progress, [[Buffer.byteLength(xml), 1]]);
});

test('reads legacy totals, negative offsets, self-closing tags and missing duration', async () => {
    const legacy = `<Workout workoutActivityType='HKWorkoutActivityTypeCycling'
        startDate='2024-08-10 09:00:00 -0700' endDate='2024-08-10T09:30:00-07:00'
        duration='0.5' durationUnit='hr' totalDistance='2' totalDistanceUnit='mi'
        totalEnergyBurned='145.8' totalEnergyBurnedUnit='kcal' />`;
    const {workouts, skipped} = await readAppleWorkouts(stream(health(legacy + item + legacy), 7));
    assert.equal(skipped, 0);
    assert.equal(workouts.length, 3);
    assert.deepEqual(workouts[0], {
        activity: 'Cycling', started_at: '2024-08-10T16:00:00.000Z',
        ended_at: '2024-08-10T16:30:00.000Z', duration_s: 1800,
        distance_m: 3218.688, active_kcal: 145.8,
    });
    assert.deepEqual(workouts[2], workouts[0]);
    assert.equal(workouts[1].duration_s, 3600);
    assert.deepEqual(await readAppleWorkouts(stream('<HealthData />')), {workouts: [], skipped: 0});
});

test('skips invalid individuals and drops unavailable or unrecognised measurements', async () => {
    const bad = [
        '<Workout/>', item.replace('HKWorkoutActivityType', ''),
        item.replace(' +0930', ''), item.replace('2024-07-01', '2024-02-30'),
        item.replace('19:30', '21:30'), item.replace('19:30', '24:00'),
        item.replace('/>', ' duration="1" durationUnit="days"/>'),
        item.replace('/>', ' duration="61" durationUnit="min"/>'),
        item.replace('/>', ' duration="0" durationUnit="sec"/>'),
    ];
    const good = `<Workout ${attrs} totalDistance="5" totalDistanceUnit="miles?"
            totalEnergyBurned="NaN" totalEnergyBurnedUnit="kcal">
        <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="900" unit="bpm"/>
        <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="1e500" unit="kcal"/>
        <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceSwimming" sum="-30" unit="m"/>
    </Workout>`;
    const result = await readAppleWorkouts(stream(health(bad.join('') + good)));
    assert.equal(result.skipped, bad.length);
    assert.deepEqual(result.workouts, (await readAppleWorkouts(stream(health(item)))).workouts);
});

test('resumes tokens across large block boundaries', async () => {
    const base = '<!DOCTYPE HealthData [<!ELEMENT HealthData ANY>]>' +
        health('<!--' + item + '--><![CDATA[' + item + ']]>' + item);
    for (const split of ['!DOCTYPE', 'ELEMENT', 'althData', '!--', '-->', '[CDATA', ']]>', 'Workout ', '+0930', '/Health']) {
        const index = base.lastIndexOf(split) + 1;
        const result = await readAppleWorkouts(stream(' '.repeat(block - index) + base));
        assert.equal(result.workouts.length, 1, split);
        assert.equal(result.skipped, 0, split);
    }
});

test('reports progress on a long stream of unrelated records before the file ends', async () => {
    const records = Buffer.from('<Record type="HKQuantityTypeIdentifierStepCount" value="250"/>'.repeat(2000));
    const chunks = [Buffer.from('<HealthData>' + item), ...Array(32).fill(records), Buffer.from(item + '</HealthData>')];
    const size = chunks.reduce((n, chunk) => n + chunk.length, 0);
    const stream = new ReadableStream({
        pull(controller) {
            if (chunks.length) controller.enqueue(chunks.shift());
            else controller.close();
        },
    });
    const progress = [];
    const result = await readAppleWorkouts(stream, (...args) => progress.push(args));
    assert.equal(result.workouts.length, 2);
    assert.ok(progress.length >= 3);
    assert.ok(progress[0][0] < size);
    assert.equal(progress[0][1], 1);
    assert.deepEqual(progress.at(-1), [size, 2]);
    assert.equal(stream.locked, false);
});

test('rejects malformed, truncated or unsafe XML even after a valid workout', async () => {
    const bad = [
        '', '<WrongRoot/>', '<HealthData>' + item, health(item + '</Bad>'), health('garbage'),
        health(item + '<Workout'), health(item + '<!--'), health(item + '<![CDATA['),
        health(item + '<Workout sourceName=bare/>'), health('<Workout a="1" a="2"/>'),
        health('<Workout a="&#0;"/>'), health('<Workout a="&external;"/>'),
        health(item) + health(item), 'text' + health(item), health(item) + 'text',
        '<!DOCTYPE HealthData SYSTEM "external.dtd">' + health(item),
        '<!DOCTYPE HealthData [<!ENTITY ext SYSTEM "file:///private">]>' + health(item),
        health('<node>'.repeat(64) + '</node>'.repeat(64)),
    ];
    for (const xml of bad) await assert.rejects(readAppleWorkouts(stream(xml)), /Invalid/, xml);
    await assert.rejects(readAppleWorkouts(stream(Buffer.from([0xff, 0xfe]))));
});

test('caps both unfinished tags and the total workout count and cancels a failed stream', async () => {
    await assert.rejects(readAppleWorkouts(stream(health('<Workout/>'.repeat(50001)))), /50,000/);
    let cancelled = false;
    const open = new ReadableStream({
        start(controller) {
            controller.enqueue(Buffer.from('<HealthData><!--' + 'x'.repeat(1024 * 1024 + block)));
        },
        cancel() { cancelled = true; },
    });
    await assert.rejects(readAppleWorkouts(open), /Invalid/);
    assert.equal(cancelled, true);
    assert.equal(open.locked, false);
});
