const backdrop = [53, 64, 72];
const foreground = Uint16Array.from({ length: 256 }, (_, excess) => {
  const t = Math.min(1, Math.max(0, (excess - 6) / 26));
  return Math.round(256 * (1 - t * t * (3 - 2 * t)));
});

export function keyGreen(rgba) {
  for (let i = 0; i < rgba.length; i += 4) {
    const red = rgba[i];
    const green = rgba[i + 1];
    const blue = rgba[i + 2];
    const other = Math.max(red, blue);
    const excess = green - other;
    if (excess <= 0) continue;
    const keep = foreground[excess];
    const replace = 256 - keep;
    rgba[i] = (red * keep + backdrop[0] * replace + 128) >> 8;
    rgba[i + 1] = (other * keep + backdrop[1] * replace + 128) >> 8;
    rgba[i + 2] = (blue * keep + backdrop[2] * replace + 128) >> 8;
  }
}
