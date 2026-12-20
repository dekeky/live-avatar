"""Bounded, cancellable stages of a single speech request."""
import asyncio
from contextlib import asynccontextmanager

from .engine import SetupError
from .protocol import MAX_TEXT, split_script


class SpeechInput:
    """A single assistant turn can have multiple text deliveries and one finish."""

    def __init__(self):
        self.queue = asyncio.Queue()
        self.closed = False
        self.pending = 0

    def append(self, text):
        if self.closed:
            raise SetupError('当前口播已结束。')
        if self.pending + len(text) > MAX_TEXT * 4:
            raise SetupError('待朗读内容过多，请稍后再试。')
        self.pending += len(text)
        self.queue.put_nowait(text)

    def finish(self):
        if not self.closed:
            self.closed = True
            self.queue.put_nowait(None)


async def sections(text, incoming):
    for section in split_script(text):
        yield section
    if incoming is None:
        return
    while True:
        try:
            text = await asyncio.wait_for(incoming.queue.get(), .25)
        except asyncio.TimeoutError:
            # A slow LLM must not leave a short tail sitting in the audio assembler.
            yield None
            try:
                text = await asyncio.wait_for(incoming.queue.get(), 45)
            except asyncio.TimeoutError:
                incoming.finish()
                return
        if text is None:
            return
        incoming.pending -= len(text)
        for section in split_script(text):
            yield section


@asynccontextmanager
async def prefetch(iterator, capacity):
    """Keep stages independent, propagate failures and never block cleanup on a full queue."""
    queue = asyncio.Queue(maxsize=capacity)
    end = object()

    async def produce():
        try:
            async for item in iterator:
                await queue.put(item)
        except Exception as exc:
            await queue.put(exc)
        else:
            await queue.put(end)
        finally:
            await iterator.aclose()

    async def consume():
        while True:
            item = await queue.get()
            if item is end:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    task = asyncio.create_task(produce())
    try:
        yield consume()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
