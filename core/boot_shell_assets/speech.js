"use strict";

const PiruSpeech = (() => {
  // 윗입술 높이, 아랫입술 깊이, 입 너비 변화, 둥글기.
  const rest = [0, 0, 0, 0];
  const closed = [0, 0, -.045, 0];
  const open = [1.35, 10.5, .045, 0];
  const middle = [1, 7.5, .012, .1];
  const flat = [.65, 3, .045, 0];
  const spread = [.95, 4.1, .1, 0];
  const round = [1.55, 5.8, -.13, .83];
  const tight = [1.05, 3.1, -.15, 1];
  // 한글 중성 순서. 이중 모음은 입 모양을 두 번 바꿉니다.
  const vowels = [
    [open], [spread], [spread, open], [spread], [middle], [spread], [spread, middle],
    [spread], [round], [round, open], [round, spread], [round, spread], [tight, round],
    [tight], [tight, middle], [tight, spread], [tight, spread], [tight], [flat],
    [flat, spread], [spread]
  ];

  function phonemes(text) {
    const parts = [];
    for (const char of text.normalize("NFC")) {
      const hangul = char.codePointAt(0) - 0xAC00;
      if (hangul < 0 || hangul >= 11172) {
        if (/\s/u.test(char)) parts.push([rest, .22]);
        else if (/[,.!?，。！？]/u.test(char)) parts.push([rest, .75]);
        else if (/[\p{L}\p{N}]/u.test(char)) parts.push([flat, 1]);
        continue;
      }
      const onset = Math.floor(hangul / 588);
      const vowel = Math.floor(hangul / 28) % 21;
      const coda = hangul % 28;
      if ([6, 7, 8, 17].includes(onset)) parts.push([closed, .25]); // ㅁ ㅂ ㅃ ㅍ
      else if (onset !== 11) parts.push([flat, .16]);
      for (const shape of vowels[vowel]) parts.push([shape, .8 / vowels[vowel].length]);
      if ([10, 14, 16, 17, 18, 26].includes(coda)) parts.push([closed, .25]);
      else if (coda) parts.push([flat, .16]);
    }
    return parts;
  }

  function timeline(text, duration, marks = []) {
    const frames = [];
    function append(word, start, span) {
      const parts = phonemes(word);
      const total = parts.reduce((sum, [, weight]) => sum + weight, 0);
      for (const [shape, weight] of parts) {
        const end = start + span * weight / total;
        frames.push({start, end, shape});
        start = end;
      }
    }
    for (const [index, mark] of marks.entries()) {
      if (!Array.isArray(mark)) continue;
      const [start, span, word] = mark;
      if (!Number.isFinite(start) || start < 0 || !Number.isFinite(span) || span <= 0 || typeof word !== "string") continue;
      const next = marks[index + 1];
      const end = next && Number.isFinite(next[0]) && next[0] > start ? Math.min(span, next[0] - start) : span;
      append(word, start, end);
    }
    if (!frames.length && duration > 0) append(text, 0, duration);
    return frames;
  }

  function sample(frames, time) {
    const index = frames.findIndex(frame => time >= frame.start && time < frame.end);
    if (index < 0) return rest;
    const frame = frames[index];
    const transition = Math.min(32, (frame.end - frame.start) * .32);
    const since = time - frame.start;
    const until = frame.end - time;
    let neighbor = rest;
    let blend = 0;
    if (since < transition) {
      const previous = frames[index - 1];
      if (previous && frame.start - previous.end < 25) neighbor = previous.shape;
      blend = (1 - since / transition) * .5;
    } else if (until < transition) {
      const next = frames[index + 1];
      if (next && next.start - frame.end < 25) neighbor = next.shape;
      blend = (1 - until / transition) * .5;
    }
    return frame.shape.map((value, component) => value + (neighbor[component] - value) * blend);
  }

  function naturalVoice(voices) {
    const ava = voices.find(voice => /\bava\b/i.test(voice.name) &&
      /multilingual/i.test(voice.name) && /natural|neural|online/i.test(voice.name));
    const korean = voices.filter(voice => /^ko(?:-|$)/i.test(voice.lang) &&
      /natural|neural/i.test(voice.name));
    return ava || korean.find(voice => /sun\s*-?\s*hi|선희/i.test(voice.name)) || korean[0];
  }

  return {timeline, sample, rest, naturalVoice};
})();
