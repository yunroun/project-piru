const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../core/boot_shell_assets/speech.js"), "utf8");
const speech = vm.runInNewContext(script + "\nPiruSpeech;");

test("synced Korean vowels open, round and spread the lips differently", () => {
  const frames = speech.timeline("", 0, [[100, 200, "아"], [400, 200, "오"], [700, 200, "이"]]);
  const open = speech.sample(frames, 190);
  const round = speech.sample(frames, 490);
  const spread = speech.sample(frames, 790);
  assert.ok(open[1] > round[1] && open[1] > spread[1]);
  assert.ok(round[2] < 0 && round[3] > 0);
  assert.ok(spread[2] > open[2]);
  assert.equal(speech.sample(frames, 350), speech.rest);
});

test("bilabial consonants close the lips before and after a vowel", () => {
  const frames = speech.timeline("맘", 420);
  const initial = speech.sample(frames, 45);
  const vowel = speech.sample(frames, 210);
  const final = speech.sample(frames, 375);
  assert.equal(initial[1], 0);
  assert.ok(vowel[1] > 5);
  assert.equal(final[1], 0);
});

test("boot greeting uses SunHi Natural without substituting a different voice", () => {
  const legacy = {name: "Microsoft Heami", lang: "ko-KR"};
  const sunHi = {name: "Microsoft SunHi Online (Natural)", lang: "ko-KR"};
  const inJoon = {name: "Microsoft InJoon Online (Natural)", lang: "ko-KR"};
  const ava = {name: "Microsoft Ava Multilingual Online (Natural)", lang: "en-US"};
  const localized = {name: "Microsoft 선희 온라인(자연스러움)", lang: "ko-KR"};
  assert.equal(speech.naturalVoice([legacy, ava, inJoon]), undefined);
  assert.equal(speech.naturalVoice([legacy, inJoon, ava, sunHi]), sunHi);
  assert.equal(speech.naturalVoice([localized]), localized);
});

test("unmarked audio opens the mouth with volume and closes it below the noise floor", () => {
  assert.equal(speech.volumePose(0.008), speech.rest);
  assert.ok(speech.volumePose(.03)[1] > 0);
  assert.ok(speech.volumePose(.12)[1] > speech.volumePose(.03)[1]);
  assert.equal(speech.volumePose(.22)[1], speech.volumePose(.5)[1]);
});
