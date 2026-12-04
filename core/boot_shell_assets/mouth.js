"use strict";

const PiruMouth = (() => {
  const clamp = (value, min = 0, max = 1) => Math.max(min, Math.min(max, value));
  const lerp = (a, b, amount) => a + (b - a) * amount;
  const smooth = value => {
    const t = clamp(value);
    return t * t * (3 - 2 * t);
  };

  // 원본 이미지 좌표의 입꼬리와 입술 안쪽 중앙. 배열 순서는 아, 오, 이입니다.
  const rest = {left: 499, right: 612, ends: [596, 593], gap: [604, 604]};
  const atlas = [
    {left: 254, right: 484, ends: [320, 319], gap: [292, 413], skinScale: 3.1},
    {left: 1038, right: 1141, ends: [353, 353], gap: [312, 388], skinScale: 3.1},
    {left: 1675, right: 1955, ends: [322, 321], gap: [327, 370], skinScale: 2.9}
  ];
  const targets = [
    {left: 500, right: 611, ends: [598, 596], gap: [598, 627]},
    {left: 525, right: 585, ends: [608, 606], gap: [598, 623]},
    {left: 491, right: 619, ends: [598, 596], gap: [599, 614]}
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

  function makeRenderer(ctx, image, sheet) {
    const canvas = ctx.canvas;
    const scaleX = canvas.width / image.naturalWidth;
    const scaleY = canvas.height / image.naturalHeight;
    const bounds = {left: rest.left - 37, right: rest.right + 37, top: rest.ends[1] - 24, bottom: rest.gap[1] + 62};
    const x = Math.floor(bounds.left * scaleX);
    const y = Math.floor(bounds.top * scaleY);
    const width = Math.ceil(bounds.right * scaleX) - x;
    const height = Math.ceil(bounds.bottom * scaleY) - y;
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
    // 양쪽 볼의 색을 기준으로 입 모양 이미지의 조명을 초상화에 맞춥니다.
    samplePixel(neutral, (rest.left - 22) * scaleX - x, (rest.ends[0] - 3) * scaleY - y, face);
    samplePixel(neutral, (rest.right + 22) * scaleX - x, (rest.ends[1] - 3) * scaleY - y, sample);
    const skin = face.map((value, channel) => (value + sample[channel]) / 2);
    const corrections = atlas.map(shape => {
      samplePixel(texture, shape.left - 26, shape.ends[0], face);
      samplePixel(texture, shape.right + 26, shape.ends[1], sample);
      return skin.map((value, channel) => value - (face[channel] + sample[channel]) / 2);
    });

    return pose => {
      const {weights, amount} = poseWeights(pose);
      if (amount < .015) return;
      const field = key => lerp(rest[key], targets.reduce((sum, shape, i) => sum + shape[key] * weights[i], 0), amount);
      const anchors = key => rest[key].map((value, index) =>
        lerp(value, targets.reduce((sum, shape, i) => sum + shape[key][index] * weights[i], 0), amount));
      const target = {left: field("left"), right: field("right"), ends: anchors("ends"), gap: anchors("gap")};

      for (let col = 0; col < width; col++) {
        const portraitX = (x + col) / scaleX;
        const u = (portraitX - target.left) / (target.right - target.left);
        const edgeX = smooth((portraitX - bounds.left - 1) / 28) * smooth((bounds.right - 1 - portraitX) / 28);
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
          const portraitY = (y + row) / scaleY;
          const offset = (row * width + col) * 4;
          const mask = edgeX * smooth((portraitY - bounds.top - 1) / 18) * smooth((bounds.bottom - 1 - portraitY) / 22);
          const inMouth = u > 0 && u < 1 && portraitY > top && portraitY < bottom;
          const inner = inMouth ? (portraitY - top) / (bottom - top) : 0;
          const above = portraitY <= top;
          const distance = portraitY - (above ? top : bottom);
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
              for (let c = 0; c < 3; c++) {
                lips[c] += weights[i] * (sample[c] + corrections[i][c] * (inMouth ? .45 : 1));
              }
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
