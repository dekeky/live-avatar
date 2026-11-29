const foreground = Uint16Array.from({ length: 256 }, (_, excess) => {
  const t = Math.min(1, Math.max(0, (excess - 6) / 26));
  return Math.round(256 * (1 - t * t * (3 - 2 * t)));
});

export function hasGreenBackdrop({ data, width, height }) {
  const samples = 24;
  let green = 0;
  let edge = 0;
  for (let y = 0; y < samples; y++) {
    for (let x = 0; x < samples; x++) {
      if (y >= 3 && x >= 3 && x < samples - 3) continue;
      const offset = (Math.floor(y * height / samples) * width + Math.floor(x * width / samples)) * 4;
      if (data[offset + 1] - Math.max(data[offset], data[offset + 2]) >= 15) green++;
      edge++;
    }
  }
  return green * 5 >= edge * 3;
}

export function keyGreen(rgba) {
  for (let i = 0; i < rgba.length; i += 4) {
    const other = Math.max(rgba[i], rgba[i + 2]);
    const excess = rgba[i + 1] - other;
    if (excess <= 6) continue;
    const keep = foreground[excess];
    rgba[i + 1] = Math.min(rgba[i + 1], other + 6);
    rgba[i + 3] = (rgba[i + 3] * keep + 128) >> 8;
  }
}
