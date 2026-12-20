"""Offline WebRTC smoke test. No model download or external signaling service is required."""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection, RTCSessionDescription

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from avatar import app as service


class Signal:
    headers = {'host': 'localhost', 'origin': 'http://localhost'}
    url = SimpleNamespace(path='/ws/session')

    def __init__(self):
        self.requests = asyncio.Queue()
        self.responses = asyncio.Queue()

    async def accept(self):
        pass

    async def close(self):
        pass

    async def receive_text(self):
        return json.dumps(await self.receive_json())

    async def receive_json(self):
        return await self.requests.get()

    async def send_json(self, message):
        await self.responses.put(message)

    async def until(self, kind, stage=None):
        while True:
            message = await asyncio.wait_for(self.responses.get(), 15)
            if message['type'] == 'error':
                raise RuntimeError(message['message'])
            if message['type'] == kind and (stage is None or message.get('stage') == stage):
                return message


async def check():
    signal = Signal()
    send = signal.requests.put_nowait
    config = RTCConfiguration(iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE)
    peer = RTCPeerConnection(config)
    received = {'audio': [], 'video': []}
    audible = 0
    consumers = []

    async def consume(track):
        nonlocal audible
        while True:
            frame = await track.recv()
            received[track.kind].append((time.monotonic(), frame.pts))
            if track.kind == 'audio' and np.abs(frame.to_ndarray()).max() > 120:
                audible += 1

    @peer.on('track')
    def track_ready(track):
        consumers.append(asyncio.create_task(consume(track)))

    for kind in received:
        peer.addTransceiver(kind, direction='recvonly')
    session = asyncio.create_task(service.run_preview_session(signal))
    try:
        await peer.setLocalDescription(await peer.createOffer())
        send(dict(type='offer', sdp=peer.localDescription.sdp))
        answer = await signal.until('answer')
        await peer.setRemoteDescription(RTCSessionDescription(sdp=answer['sdp'], type='answer'))
        await signal.until('status', 'preview')
        send(dict(type='speak', request={'text': '第一次播放。' * 10}))
        await signal.until('playback', 'playing')
        begin = time.monotonic()
        send(dict(type='cancel'))
        await signal.until('cancelled')
        print('Cancel acknowledgement %.1f ms' % (1000 * (time.monotonic() - begin)))
        send(dict(type='speak', request={'text': '连续测试，第一部分。' * 4, 'speed': 1.2}, continuous=True))
        await signal.until('status', 'generating')
        send(dict(type='append', text='另一部分，继续播放。' * 3))
        send(dict(type='finish'))
        done = await signal.until('done')
        if abs(done['seconds'] - 4.375) > .001:
            raise AssertionError('Missing speech samples')
        await asyncio.sleep(.45)
        for kind, frames in received.items():
            if len(frames) < 90 or any(b[1] <= a[1] for a, b in zip(frames, frames[1:])):
                raise AssertionError(f'Insufficient frames or non-monotonic {kind} timestamps')
            intervals = 1000 * np.diff([pair[0] for pair in frames])
            print('%s: %d frames, p95 %.1f ms, max %.1f ms' %
                  (kind, len(frames), np.percentile(intervals, 95), intervals.max()))
        if audible < 80:
            raise AssertionError('Missing audible speech')
        for report in (await peer.getStats()).values():
            if report.type == 'inbound-rtp':
                print(f'{report.kind}: received {report.packetsReceived}, lost {report.packetsLost}')
    finally:
        send(dict(type='close'))
        try:
            await asyncio.wait_for(session, 5)
        finally:
            for task in consumers:
                task.cancel()
            await asyncio.gather(*consumers, return_exceptions=True)
            await peer.close()


async def main():
    with tempfile.TemporaryDirectory() as tmp, patch.dict(
        os.environ, AVATAR_MODE='demo', AVATAR_CHARACTER_ROOT=tmp, AVATAR_RTC_PUBLIC_IP=''
    ), patch('aioice.ice.get_host_addresses', return_value=['127.0.0.1']):
        async with service.lifespan(service.app):
            await check()


if __name__ == '__main__':
    asyncio.run(main())
