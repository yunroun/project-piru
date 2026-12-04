"use strict";

const PiruMouth = (() => {
  const clamp = (value, min = 0, max = 1) => Math.max(min, Math.min(max, value));
  const lerp = (a, b, amount) => a + (b - a) * amount;
  const smooth = value => {
    const t = clamp(value);
    return t * t * (3 - 2 * t);
  };

  // 원본 이미지 좌표의 입꼬리와 입술 안쪽 중앙. 배열 순서는 아, 오, 이입니다.
  const rest = {left: 476, right: 634, ends: [610, 608], gap: [628, 628]};
  const atlas = [
    {left: 231, right: 499, ends: [327, 326], gap: [312, 406], skinScale: 2.6},
    {left: 1039, right: 1142, ends: [350, 351], gap: [335, 369], skinScale: 2.8},
    {left: 1668, right: 1967, ends: [308, 309], gap: [316, 350], skinScale: 2.4}
  ];
  const targets = [
    {left: 484, right: 624, ends: [619, 617], gap: [621, 648]},
    {left: 515, right: 593, ends: [631, 629], gap: [622, 646]},
    {left: 476, right: 639, ends: [612, 610], gap: [621, 636]}
  ];

  function curve(shape, u, edge) {
    const t = clamp(u);
    const middle = (shape.ends[0] + shape.ends[1]) / 2;
    return lerp(shape.ends[0], shape.ends[1], t) + (shape.gap[edge] - middle) * 4 * t * (1 - t);
  }

  function samplePixel(image, x, y, out) {
    x = clamp(x, 0, image.width - 1);
    y = clamp(y, 0, image.height - 1);
    const x0 = Math.floor(x);
    const y0 = Math.floor(y);
    const dx = x - x0;
    const dy = y - y0;
    const i = (y0 * image.width + x0) * 4;
    const stepX = x0 < image.width - 1 ? 4 : 0;
    const stepY = y0 < image.height - 1 ? image.width * 4 : 0;
    for (let c = 0; c < 3; c++) {
      const j = i + c;
      out[c] = lerp(lerp(image.data[j], image.data[j + stepX], dx),
        lerp(image.data[j + stepY], image.data[j + stepY + stepX], dx), dy);
    }
  }

  function poseWeights([lift, drop, spread, rounding]) {
    const o = clamp(rounding);
    const i = (1 - o) * clamp((spread - .044) / .053);
    const a = 1 - o - i;
    return {weights: [a, o, i], amount: clamp((lift + drop) / (a * 11.85 + o * 7.3 + i * 5.05))};
  }

  function makeRenderer(ctx, photo, sheet) {
    const canvas = ctx.canvas;
    const scaleX = canvas.width / photo.naturalWidth;
    const scaleY = canvas.height / photo.naturalHeight;
    const x = Math.floor(440 * scaleX);
    const y = Math.floor(583 * scaleY);
    const width = Math.ceil(668 * scaleX) - x;
    const height = Math.ceil(700 * scaleY) - y;
    const neutral = ctx.getImageData(x, y, width, height);
    const output = ctx.createImageData(width, height);
    const scratch = document.createElement("canvas");
    scratch.width = sheet.naturalWidth;
    scratch.height = sheet.naturalHeight;
    const source = scratch.getContext("2d", {willReadFrequently: true});
    if (!source) return () => {};
    source.drawImage(sheet, 0, 0);
    const texture = source.getImageData(0, 0, scratch.width, scratch.height);
    const face = [0, 0, 0];
    const lips = [0, 0, 0];
    const sample = [0, 0, 0];

    return pose => {
      const {weights, amount} = poseWeights(pose);
      if (amount < .015) return;
      const field = key => lerp(rest[key], targets.reduce((sum, shape, i) => sum + shape[key] * weights[i], 0), amount);
      const anchors = key => rest[key].map((value, index) =>
        lerp(value, targets.reduce((sum, shape, i) => sum + shape[key][index] * weights[i], 0), amount));
      const target = {left: field("left"), right: field("right"), ends: anchors("ends"), gap: anchors("gap")};

      for (let col = 0; col < width; col++) {
        const photoX = (x + col) / scaleX;
        const u = (photoX - target.left) / (target.right - target.left);
        const edgeX = smooth((photoX - 441) / 34) * smooth((667 - photoX) / 33);
        const top = curve(target, u, 0);
        const bottom = curve(target, u, 1);
        const seam = curve(rest, u, 0);
        const neutralX = lerp(rest.left, rest.right, u);
        const textureColumns = atlas.map(shape => ({
          x: lerp(shape.left, shape.right, u),
          top: curve(shape, u, 0),
          bottom: curve(shape, u, 1)
        }));
        for (let row = 0; row < height; row++) {
          const photoY = (y + row) / scaleY;
          const offset = (row * width + col) * 4;
          const mask = edgeX * smooth((photoY - 584) / 22) * smooth((699 - photoY) / 30);
          const inMouth = u > 0 && u < 1 && photoY > top && photoY < bottom;
          const inner = inMouth ? (photoY - top) / (bottom - top) : 0;
          const above = photoY <= top;
          const distance = photoY - (above ? top : bottom);
          samplePixel(neutral, neutralX * scaleX - x, (seam + (inMouth ? 0 : distance)) * scaleY - y, face);
          const textureMix = inMouth ? 1 : Math.min(1, amount * 1.5) *
            smooth((u + .2) / .21) * smooth((1.2 - u) / .21) * smooth((30 - Math.abs(distance)) / 21) * .82;
          lips.fill(0);
          if (textureMix > 0) {
            for (let i = 0; i < atlas.length; i++) {
              if (weights[i] < .001) continue;
              const band = textureColumns[i];
              const sourceY = inMouth ? lerp(band.top, band.bottom, inner) :
                (above ? band.top : band.bottom) + distance * atlas[i].skinScale;
              samplePixel(texture, band.x, sourceY, sample);
              for (let c = 0; c < 3; c++) lips[c] += weights[i] * sample[c];
            }
          }
          for (let c = 0; c < 3; c++) {
            output.data[offset + c] = lerp(neutral.data[offset + c], lerp(face[c], lips[c], textureMix), mask);
          }
          output.data[offset + 3] = neutral.data[offset + 3];
        }
      }
      ctx.putImageData(output, x, y);
    };
  }

  return {makeRenderer};
})();
