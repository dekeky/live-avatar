import { keyGreen } from './chroma-key.js';

const canvas = new OffscreenCanvas(1, 1);
const context = canvas.getContext('2d', { alpha: false, willReadFrequently: true });
let writer;
let reader;
let poster;
let timestamp = 0;

async function draw(source) {
  const width = source.displayWidth ?? source.width;
  const height = source.displayHeight ?? source.height;
  const scale = Math.min(1, 1920 / Math.max(width, height));
  const w = Math.max(1, Math.round(width * scale));
  const h = Math.max(1, Math.round(height * scale));
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  context.drawImage(source, 0, 0, w, h);
  const pixels = context.getImageData(0, 0, w, h);
  keyGreen(pixels.data);
  context.putImageData(pixels, 0, 0);

  timestamp = Math.max(timestamp + 1, Math.round(performance.now() * 1000));
  const frame = new VideoFrame(canvas, { timestamp });
  try {
    await writer.write(frame);
  } finally {
    frame.close();
  }
}

function stopStream() {
  const previous = reader;
  reader = null;
  if (previous) previous.cancel().catch(() => {});
}

async function receive(current) {
  try {
    while (reader === current) {
      const { value, done } = await current.read();
      if (done) break;
      try {
        if (reader === current) await draw(value);
      } finally {
        value.close();
      }
    }
  } catch (error) {
    if (reader === current) throw error;
  } finally {
    current.releaseLock();
    if (reader === current) reader = null;
  }
}

self.onmessage = ({ data }) => {
  let task;
  if (data.output) {
    writer = data.output.getWriter();
  } else if (data.poster) {
    poster?.close();
    poster = data.poster;
    if (!reader) task = draw(poster);
  } else {
    stopStream();
    if (data.input) {
      reader = data.input.getReader();
      task = receive(reader);
    } else if (poster) {
      task = draw(poster);
    }
  }
  task?.catch(() => self.postMessage('error'));
};
