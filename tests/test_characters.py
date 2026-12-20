import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from avatar.protocol import DEFAULT_SPEED, MAX_SPEED, MAX_VIDEO, MIN_SPEED


def jpeg_bytes(width=400, height=300, color='#336699'):
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buffer, format='JPEG')
    return buffer.getvalue()


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        from avatar.characters import CharacterCatalog
        self.catalog = CharacterCatalog(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def create(self, name='李娜', idle=b'idle', idle_name='idle.mp4', work=b'work', work_name='work.mp4',
               frame=None, jpeg=b'JPEG'):
        frame = jpeg_bytes() if frame is None else frame
        with patch('avatar.characters._first_frame', return_value=frame), \
                patch('avatar.characters._still_to_jpeg', return_value=jpeg) as mocked:
            character = self.catalog.create(name, idle, idle_name, work, work_name)
            mocked.assert_called_with(frame)
            return character

    def test_create_lists_character(self):
        character = self.create()
        listed = self.catalog.list()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].name, '李娜')
        self.assertIsNone(listed[0].crop)
        portrait = self.catalog.path(character, 'portrait')
        self.assertTrue(portrait.is_file())
        self.assertEqual(portrait.read_bytes(), b'JPEG')

    def test_create_is_atomic_when_frame_missing(self):
        with patch('avatar.characters._first_frame', return_value=None):
            with self.assertRaises(ValueError) as raised:
                self.catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
        self.assertEqual(str(raised.exception), '无法从动态视频读取起始帧，请换一段可播放的视频。')
        self.assertEqual(self.catalog.list(), [])
        self.assertEqual([path for path in self.root.iterdir() if path.is_dir()], [])

    def test_update_name_keeps_videos(self):
        character = self.create(jpeg=b'KEEP')
        idle = self.catalog.path(character, 'idle').read_bytes()
        work = self.catalog.path(character, 'work').read_bytes()
        portrait = self.catalog.path(character, 'portrait').read_bytes()
        updated = self.catalog.update(character.id, name='新名字')
        self.assertEqual(updated.name, '新名字')
        self.assertEqual(self.catalog.path(updated, 'idle').read_bytes(), idle)
        self.assertEqual(self.catalog.path(updated, 'work').read_bytes(), work)
        self.assertEqual(self.catalog.path(updated, 'portrait').read_bytes(), portrait)

    def test_update_work_reextracts_and_clears_crop(self):
        frame = jpeg_bytes()
        with patch('avatar.characters._first_frame', return_value=frame):
            character = self.catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
        self.catalog.set_crop(character.id, 20, 10, 128)
        self.assertIsNotNone(self.catalog.get(character.id).crop)
        new_frame = jpeg_bytes(color='#112233')
        with patch('avatar.characters._first_frame', return_value=new_frame):
            updated = self.catalog.update(character.id, work=(b'new-work', 'clip.mp4'))
        self.assertIsNone(updated.crop)
        self.assertFalse(self.catalog.path(updated, 'head').is_file())
        self.assertFalse((self.catalog.root / character.id / 'body.npy').is_file())
        self.assertEqual(self.catalog.path(updated, 'work').read_bytes(), b'new-work')

    def test_load_loop_caches_extracted_frames(self):
        frame = jpeg_bytes()
        with patch('avatar.characters._first_frame', return_value=frame):
            character = self.catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
        body = np.zeros((3, 300, 400, 3), dtype=np.uint8)
        body[1] = 9
        with patch('avatar.characters.extract_loop', return_value=body) as extract:
            loaded = np.array(self.catalog.load_loop(character, fps=25))
            self.assertEqual(loaded.shape, (3, 300, 400, 3))
            self.assertEqual(int(loaded[1, 0, 0, 0]), 9)
            again = np.array(self.catalog.load_loop(character, fps=25))
            self.assertEqual(extract.call_count, 1)
            np.testing.assert_array_equal(again, body)
        self.assertTrue((self.catalog.root / character.id / 'body.npy').is_file())
        with patch('avatar.characters._first_frame', return_value=jpeg_bytes(color='#112233')):
            self.catalog.update(character.id, work=(b'new-work', 'clip.mp4'))
        self.assertFalse((self.catalog.root / character.id / 'body.npy').is_file())

    def test_load_loop_falls_back_to_still(self):
        frame = jpeg_bytes(width=400, height=300)
        with patch('avatar.characters._first_frame', return_value=frame):
            character = self.catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
        with patch('avatar.characters.extract_loop', return_value=None):
            loaded = np.asarray(self.catalog.load_loop(character, fps=25))
        self.assertEqual(loaded.shape[0], 1)
        self.assertEqual(loaded.shape[1:3], (300, 400))

    def test_set_crop_writes_head(self):
        frame = jpeg_bytes()
        with patch('avatar.characters._first_frame', return_value=frame):
            character = self.catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
        updated = self.catalog.set_crop(character.id, 16, 16, 96)
        self.assertEqual(updated.crop, {'x': 16, 'y': 16, 'size': 96})
        with Image.open(self.catalog.path(updated, 'head')) as head:
            self.assertEqual(head.size, (512, 512))

    def test_get_missing_raises(self):
        with self.assertRaises(ValueError) as raised:
            self.catalog.get('nope')
        self.assertEqual(str(raised.exception), '找不到该形象。')

    def test_rejects_oversize_and_bad_suffix(self):
        with self.assertRaises(ValueError) as oversize:
            self.create(idle=b'x' * (MAX_VIDEO + 1), idle_name='idle.mp4')
        self.assertEqual(str(oversize.exception), '视频须为 MP4、WebM 或 MOV，最大 80 MB。')
        with self.assertRaises(ValueError) as suffix:
            self.create(idle_name='idle.gif')
        self.assertEqual(str(suffix.exception), '视频须为 MP4、WebM 或 MOV，最大 80 MB。')


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ['AVATAR_MODE'] = 'demo'
        os.environ['AVATAR_CHARACTER_ROOT'] = self.temp.name
        from fastapi.testclient import TestClient
        from avatar.app import app
        self.frame = jpeg_bytes()
        self.patcher = patch('avatar.characters._first_frame', return_value=self.frame)
        self.patcher.start()
        self.context = TestClient(app)
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        self.patcher.stop()
        self.temp.cleanup()

    def post_character(self, name='李娜'):
        return self.client.post('/api/characters', data={'name': name}, files={
            'idle': ('a.mp4', b'idle', 'video/mp4'),
            'work': ('b.mp4', b'work', 'video/mp4'),
        })

    def test_create_and_list_via_api(self):
        created = self.post_character()
        self.assertEqual(created.status_code, 200, created.text)
        body = created.json()
        self.assertIsNone(body['crop'])
        listed = self.client.get('/api/characters').json()['characters']
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['idleUrl'], f"/api/characters/{body['id']}/idle")
        idle = self.client.get(listed[0]['idleUrl'])
        self.assertEqual(idle.status_code, 200)
        self.assertEqual(idle.content, b'idle')

    def test_put_crop(self):
        body = self.post_character().json()
        cropped = self.client.put(f"/api/characters/{body['id']}/crop", json={'x': 20, 'y': 10, 'size': 100})
        self.assertEqual(cropped.status_code, 200, cropped.text)
        self.assertEqual(cropped.json()['crop'], {'x': 20, 'y': 10, 'size': 100})
        head = self.client.get(f"/api/characters/{body['id']}/head")
        self.assertEqual(head.status_code, 200)

    def test_patch_name_only(self):
        body = self.post_character().json()
        before = self.client.get(body['portraitUrl']).content
        patched = self.client.patch(f"/api/characters/{body['id']}", data={'name': '新名字'})
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()['name'], '新名字')
        self.assertEqual(self.client.get(body['portraitUrl']).content, before)

    def test_delete_character(self):
        body = self.post_character().json()
        deleted = self.client.delete(f"/api/characters/{body['id']}")
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get('/api/characters').json()['characters'], [])
        self.assertEqual(self.client.get(body['idleUrl']).status_code, 404)

    def test_character_manager_has_its_own_page_with_downloads_above_the_form(self):
        studio = self.client.get('/')
        catalog = self.client.get('/characters')
        editor = self.client.get('/characters/new')
        self.assertEqual(studio.status_code, 200)
        self.assertEqual(catalog.status_code, 200)
        self.assertEqual(editor.status_code, 200)
        self.assertIn('id="viewport"', studio.text)
        self.assertLess(studio.text.index('id="script-form"'), studio.text.index('id="viewport"'))
        for element in ('zoom', 'zoom-out', 'zoom-in', 'speed', 'speed-value'):
            self.assertIn(f'id="{element}"', studio.text)
        self.assertNotIn('id="character-form"', studio.text)
        self.assertNotIn('id="character-form"', catalog.text)
        self.assertNotIn('默认头像', studio.text)
        self.assertNotIn("new Option('默认头像'", self.client.get('/static/studio.js').text)
        for element in ('crop-panel', 'character-list'):
            self.assertIn(f'id="{element}"', catalog.text)
        self.assertIn('class="cast-grid"', catalog.text)
        self.assertIn('cast-tile-new', catalog.text)
        self.assertIn('id="character-picks"', studio.text)
        for element in ('character-form', 'idle-file', 'work-file', 'idle-preview', 'work-preview'):
            self.assertIn(f'id="{element}"', editor.text)
        self.assertLess(catalog.text.index('/static/agent-avatar/index.html'), catalog.text.index('id="character-list"'))
        self.assertLess(catalog.text.index('/static/agent-avatar/AgentAvatarExtension.zip'), catalog.text.index('id="character-list"'))
        self.assertLess(editor.text.index('id="idle-preview"'), editor.text.index('id="work-preview"'))
        self.assertLess(editor.text.index('id="work-file"'), editor.text.index('id="crop-stage"'))
        self.assertIn('id="crop-panel"', editor.text)
        self.assertIn('第一帧', editor.text)
        created = self.post_character().json()
        edit = self.client.get(f"/characters/{created['id']}/edit")
        self.assertEqual(edit.status_code, 200)
        self.assertIn('id="character-form"', edit.text)

    def test_config_includes_video_limits(self):
        config = self.client.get('/api/config')
        self.assertEqual(config.status_code, 200, config.text)
        self.assertEqual(config.json()['maxVideo'], MAX_VIDEO)

    def test_config_includes_speed_bounds(self):
        payload = self.client.get('/api/config').json()
        self.assertEqual(payload['minSpeed'], MIN_SPEED)
        self.assertEqual(payload['maxSpeed'], MAX_SPEED)
        self.assertEqual(payload['defaultSpeed'], DEFAULT_SPEED)

    def test_session_unknown_character_id(self):
        for endpoint in ('/ws/session', '/ws/agent-session'):
            with self.subTest(endpoint=endpoint), self.client.websocket_connect(endpoint) as socket:
                socket.send_text(json.dumps({
                    'type': 'offer',
                    'sdp': 'v=0',
                    'character_id': 'deadbeef',
                }))
                event = socket.receive_json()
                self.assertEqual(event.get('type'), 'error')
                self.assertEqual(event.get('message'), '找不到该形象。')

    def test_speak_before_preview_session(self):
        with self.client.websocket_connect('/ws/session') as socket:
            socket.send_text(json.dumps({
                'type': 'speak',
                'request': {
                    'text': '你好。',
                    'speaker': 'Vivian',
                    'language': 'Chinese',
                },
            }))
            event = socket.receive_json()
        self.assertEqual(event.get('type'), 'error')
        self.assertEqual(event.get('message'), '请先点击预览建立连接。')

    def test_preview_allows_uncropped_character(self):
        body = self.post_character().json()
        with self.client.websocket_connect('/ws/session') as socket:
            socket.send_text(json.dumps({
                'type': 'offer',
                'sdp': 'v=0',
                'character_id': body['id'],
            }))
            event = socket.receive_json()
        self.assertEqual(event.get('type'), 'error')
        self.assertNotEqual(event.get('message'), '请先框选数字人头部。')


if __name__ == '__main__':
    unittest.main()
