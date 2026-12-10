import unittest

from cuntrol.telegram_format import formatted_chunks


class TelegramFormatTests(unittest.TestCase):
    def test_inline_bold_offsets_follow_telegram_utf16_units(self):
        self.assertEqual([('🚀 go now', [{'type': 'bold', 'offset': 6, 'length': 3}])],
                         formatted_chunks('🚀 go **now**'))

    def test_bold_span_continues_in_the_next_chunk(self):
        self.assertEqual([('ab cd', [{'type': 'bold', 'offset': 3, 'length': 2}]), ('ef', [{'type': 'bold', 'offset': 0, 'length': 2}])],
                         formatted_chunks('ab **cdef**', size=5))

    def test_internal_citations_and_local_markdown_paths_are_removed(self):
        text = 'Done.\n![Screenshot](/home/veit/private/image.jpg)\n<oai-mem-citation>MEMORY.md:1</oai-mem-citation>'
        self.assertEqual('Done.\nScreenshot', formatted_chunks(text)[0][0])


if __name__ == '__main__':
    unittest.main()
