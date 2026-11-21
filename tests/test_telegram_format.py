import unittest

from cuntrol.telegram_format import formatted_chunks


class TelegramFormatTests(unittest.TestCase):
    def test_inline_bold_offsets_follow_telegram_utf16_units(self):
        self.assertEqual([('🚀 go now', [{'type': 'bold', 'offset': 6, 'length': 3}])],
                         formatted_chunks('🚀 go **now**'))

    def test_final_answer_is_bold_across_chunks(self):
        parts = formatted_chunks('**Done** and checked', final=True, size=8)
        self.assertEqual('Done and checked', ''.join(text for text, _ in parts))
        self.assertTrue(all(entities == [{'type': 'bold', 'offset': 0,
                                          'length': len(text.encode('utf-16-le')) // 2}]
                            for text, entities in parts))

    def test_internal_citations_and_local_markdown_paths_are_removed(self):
        text = 'Done.\n![Screenshot](/home/veit/private/image.jpg)\n<oai-mem-citation>MEMORY.md:1</oai-mem-citation>'
        self.assertEqual('Done.\nScreenshot', formatted_chunks(text)[0][0])


if __name__ == '__main__':
    unittest.main()
