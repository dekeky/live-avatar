import unittest

from pydantic import ValidationError

from avatar.protocol import SpeechRequest, filter_script_text


class ScriptFilterTests(unittest.TestCase):
    def test_keeps_chinese_english_punctuation(self):
        text = '你好 Hello, 世界！这是一段测试。'
        self.assertEqual(filter_script_text(text), text)

    def test_strips_emoji_and_symbols(self):
        self.assertEqual(filter_script_text('你好🎉emoji😀'), '你好emoji')
        self.assertEqual(filter_script_text('价格$100 @user #tag'), '价格100 user tag')

    def test_keeps_whitespace(self):
        self.assertEqual(filter_script_text('a\tb\nc'), 'a\tb\nc')

    def test_speech_request_sanitizes(self):
        request = SpeechRequest(text='你好🎉，世界！')
        self.assertEqual(request.text, '你好，世界！')

    def test_speech_request_rejects_empty_after_filter(self):
        with self.assertRaises(ValidationError) as raised:
            SpeechRequest(text='🎉😀$$')
        self.assertIn('中英文', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
