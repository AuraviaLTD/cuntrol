import base64
import json
import os
import struct
import tempfile
import threading
import unittest
import zlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from cuntrol.attachments import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES, attachment_bytes
from cuntrol.server import App, handler_for
from cuntrol.sources import read_records
from cuntrol.store import Store


def png(red=80, width=1, height=1):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes((0, red, 30, 50)))) + chunk(b'IEND', b''))


def mp4(payload=b'video'):
    def atom(kind, data):
        return struct.pack('>I', len(data) + 8) + kind + data
    return atom(b'ftyp', b'isom\x00\x00\x02\x00isomiso2') + atom(b'moov', b'') + atom(b'mdat', payload)


def record(attachments, identifier='result', visibility='team'):
    return dict(id=identifier, title='Verified example result', project='Example', status='Done',
                visibility=visibility, team_safe=visibility == 'team', attachments=attachments)


class AttachmentSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / 'records'
        self.source.mkdir()
        self.assets = self.source / 'assets'
        self.assets.mkdir()
        self.image = self.assets / 'result.png'
        self.image.write_bytes(png())
        self.config = {'sources': [{'path': str(self.source), 'visibility': 'team'}]}

    def tearDown(self):
        self.temp.cleanup()

    def write(self, attachments):
        (self.source / 'result.json').write_text(json.dumps(record(attachments)))

    def test_structured_result_survives_snapshot_and_changes_revision(self):
        result = [dict(type='table', title='Provider comparison', columns=['Provider', 'Price'], rows=[['Example', 23.4]],
                       sources=[dict(label='Official prices', url='https://example.org/pricing')]),
                  dict(type='metrics', title='Pilot', items=[dict(label='Nodes', value=3, detail='Measured inventory')])]
        self.write(result)
        store = Store(self.root / 'state.sqlite3')
        store.import_cards(read_records(self.config))
        first = store.snapshot()[0]
        self.assertEqual([['Example', '23.4']], first['attachments'][0]['rows'])
        self.assertEqual('3', first['attachments'][1]['items'][0]['value'])
        self.assertEqual(result[0]['sources'], first['attachments'][0]['sources'])
        result[0]['rows'][0][1] = 25
        self.write(result)
        store.import_cards(read_records(self.config))
        self.assertNotEqual(first['revision'], store.snapshot()[0]['revision'])

    def test_invalid_shapes_and_bounds_fail_closed(self):
        invalid = [dict(type='html', html='<script>alert(1)</script>'),
                   dict(type='table', columns=['A'], rows=[[{'html': 'nested markup'}]]),
                   dict(type='table', columns=['A'], rows=[['A', 'B']]),
                   dict(type='table', columns=['A'] * 11, rows=[['v'] * 11]),
                   dict(type='table', columns=['A'], rows=[['v']] * 51),
                   dict(type='table', columns=['A'], rows=[[float('nan')]]),
                   dict(type='metrics', items=[dict(label='A', value=1)] * 13),
                   dict(type='metrics', items=[dict(label='A', value='v' * 121)])]
        for item in invalid:
            with self.subTest(kind=item['type']):
                self.write([item])
                with self.assertRaises(ValueError):
                    read_records(self.config)
        self.write([dict(type='metrics', items=[dict(label='A', value=1)])] * 9)
        with self.assertRaises(ValueError):
            read_records(self.config)

    def test_source_links_are_bounded_plain_http_links(self):
        for url in ['javascript:alert(1)', 'data:text/html,hello', 'file:///etc/passwd',
                    '//example.org/image', 'https://user:secret@example.org/', 'https://example.org/\nheader',
                    'http://example.org:99999', 'https://example.org\\@evil.invalid/']:
            with self.subTest(url=url):
                self.write([dict(type='metrics', items=[dict(label='A', value=1)], sources=[dict(label='Source', url=url)])])
                with self.assertRaises(ValueError):
                    read_records(self.config)

    def test_image_path_is_opaque_and_content_changes_revision(self):
        self.write([dict(type='image', path='assets/result.png', alt='A verified chart')])
        registry = {}
        first = read_records(self.config, registry)[0]
        attachment = first['attachments'][0]
        self.assertNotIn('path', attachment)
        self.assertNotIn(self.temp.name, json.dumps(first))
        self.assertEqual((1, 1), (attachment['width'], attachment['height']))
        self.assertIn('?scope=team', attachment['url'])
        asset = next(iter(registry.values()))
        self.assertEqual(png(), attachment_bytes(asset)[0])
        self.image.write_bytes(png(180))
        with self.assertRaises(ValueError):
            attachment_bytes(asset)
        second = read_records(self.config)[0]
        self.assertNotEqual(first['attachments'][0]['url'], second['attachments'][0]['url'])

    def test_image_paths_cannot_escape_source_or_follow_links(self):
        external = self.root / 'private.png'
        external.write_bytes(png())
        (self.assets / 'link.png').symlink_to(external)
        (self.assets / 'directory').symlink_to(self.root, target_is_directory=True)
        os.link(external, self.assets / 'hard.png')
        for path in ['../private.png', '/tmp/private.png', 'assets/../../private.png',
                     'assets/../result.json', 'https://example.org/tracker.png', 'assets/link.png',
                     'assets/directory/private.png', 'assets/hard.png', 'assets\\result.png']:
            with self.subTest(path=path):
                self.write([dict(type='image', path=path, alt='Chart')])
                with self.assertRaises((ValueError, OSError)):
                    read_records(self.config)
        self.image.unlink()
        self.image.symlink_to(external)
        self.write([dict(type='image', path='assets/result.png', alt='Chart')])
        with self.assertRaises(OSError):
            read_records(self.config)

    def test_image_format_size_and_dimensions_are_bounded(self):
        self.write([dict(type='image', path='assets/result.png', alt='Chart')])
        for data in [b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', png()[:33] + png()[-12:],
                     png(width=8193), b'X' * (MAX_IMAGE_BYTES + 1)]:
            self.image.write_bytes(data)
            with self.assertRaises(ValueError):
                read_records(self.config)

    def test_video_path_is_opaque_bounded_and_content_bound(self):
        video = self.assets / 'result.mp4'
        video.write_bytes(mp4())
        self.write([dict(type='video', path='assets/result.mp4', alt='Verified short clip')])
        registry = {}
        first = read_records(self.config, registry)[0]
        attachment = first['attachments'][0]
        self.assertEqual('video', attachment['type'])
        self.assertNotIn('path', attachment)
        self.assertNotIn(self.temp.name, json.dumps(first))
        asset = next(iter(registry.values()))
        self.assertEqual((mp4(), 'video/mp4'), attachment_bytes(asset))
        video.write_bytes(mp4(b'changed'))
        with self.assertRaises(ValueError):
            attachment_bytes(asset)
        second = read_records(self.config)[0]
        self.assertNotEqual(attachment['url'], second['attachments'][0]['url'])
        for invalid in [b'not an mp4', mp4() + b'x', b'X' * (MAX_VIDEO_BYTES + 1)]:
            video.write_bytes(invalid)
            with self.assertRaises(ValueError):
                read_records(self.config)

    def test_image_source_root_and_ancestors_cannot_be_symlinks(self):
        self.write([dict(type='image', path='assets/result.png', alt='Chart')])
        root_link = self.root / 'linked-source'
        root_link.symlink_to(self.source, target_is_directory=True)
        ancestor_link = self.root / 'linked-parent'
        ancestor_link.symlink_to(self.root, target_is_directory=True)
        for source in [root_link, ancestor_link / 'records']:
            with self.subTest(source=source.name):
                with self.assertRaises(OSError):
                    read_records({'sources': [dict(path=str(source), visibility='team')]})

    def test_jpeg_is_served_as_raster_and_rejects_a_truncated_frame(self):
        data = base64.b64decode(
            '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcp'
            'LDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy'
            'MjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAA'
            'AAAAAAAA/8QAFQEBAQAAAAAAAAAAAAAAAAAAAgX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCXAEqP/9k=')
        image = self.assets / 'result.jpg'
        image.write_bytes(data)
        self.write([dict(type='image', path='assets/result.jpg', alt='Example photo')])
        registry = {}
        result = read_records(self.config, registry)[0]['attachments'][0]
        self.assertEqual((1, 1), (result['width'], result['height']))
        self.assertEqual((data, 'image/jpeg'), attachment_bytes(next(iter(registry.values()))))
        for malformed in [data[:20], data[:data.index(b'\xff\xda')] + b'\xff\xd9']:
            image.write_bytes(malformed)
            with self.assertRaises(ValueError):
                read_records(self.config)


class AttachmentHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sources = []
        for visibility in ('team', 'private'):
            source = self.root / visibility
            (source / 'assets').mkdir(parents=True)
            (source / 'assets' / 'result.png').write_bytes(png(80 if visibility == 'team' else 180))
            (source / 'result.json').write_text(json.dumps(record(
                [dict(type='image', path='assets/result.png', alt='Example chart')], visibility, visibility)))
            self.sources.append(dict(path=str(source), visibility=visibility))
        self.app = App({'sources': self.sources}, self.root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.origin = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = 'cuntrol=' + self.app.session

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.instance_lock.close()
        self.temp.cleanup()

    def get(self, path, headers=None):
        request_headers = {'Cookie': self.cookie}
        request_headers.update(headers or {})
        connection = HTTPConnection('127.0.0.1', self.port, timeout=3)
        connection.request('GET', path, headers=request_headers)
        response = connection.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        connection.close()
        return result

    def url(self, visibility='team'):
        card = next(c for c in self.app.snapshot()['cards'] if c['visibility'] == visibility)
        return card['attachments'][0]['url']

    def test_images_require_owner_auth_and_match_card_scope(self):
        team, private = self.url(), self.url('private')
        self.assertEqual(401, self.get(team, {'Cookie': ''})[0])
        self.assertEqual(403, self.get(team, {'Host': 'other.invalid'})[0])
        self.assertEqual(404, self.get(private.replace('scope=private', 'scope=team'))[0])
        self.assertEqual(404, self.get(team.split('?')[0])[0])
        self.assertEqual(404, self.get(team + '&scope=private')[0])
        for url, data in [(team, png()), (private, png(180))]:
            status, body, headers = self.get(url)
            self.assertEqual(200, status)
            self.assertEqual(data, body)
            self.assertEqual('image/png', headers['Content-Type'])
            self.assertEqual('no-store', headers['Cache-Control'])
            self.assertEqual('nosniff', headers['X-Content-Type-Options'])
        self.assertNotEqual(team.split('?')[0], private.split('?')[0])

    def test_old_image_urls_expire_after_file_change_and_card_removal(self):
        original = self.url()
        (self.root / 'team' / 'assets' / 'result.png').write_bytes(png(100))
        self.assertEqual(404, self.get(original)[0])
        current = self.url()
        self.assertNotEqual(original, current)
        self.assertEqual(200, self.get(current)[0])
        (self.root / 'team' / 'result.json').unlink()
        self.assertEqual(404, self.get(current)[0])

    def test_video_is_owner_scoped_and_supports_byte_ranges(self):
        source = self.root / 'team'
        (source / 'assets' / 'clip.mp4').write_bytes(mp4(b'payload'))
        (source / 'result.json').write_text(json.dumps(record(
            [dict(type='video', path='assets/clip.mp4', alt='Example clip')], visibility='team')))
        self.app.refresh()
        url = self.url()
        status, body, headers = self.get(url, {'Range': 'bytes=0-7'})
        self.assertEqual(206, status)
        self.assertEqual(mp4(b'payload')[:8], body)
        self.assertEqual('video/mp4', headers['Content-Type'])
        self.assertEqual('bytes', headers['Accept-Ranges'])
        self.assertTrue(headers['Content-Range'].startswith('bytes 0-7/'))
        self.assertEqual(416, self.get(url, {'Range': 'bytes=99999-100000'})[0])

    def test_a_pdf_opens_from_the_card_with_its_name(self):
        source = self.root / 'team'
        (source / 'assets' / 'angebot entwurf.pdf').write_bytes(b'%PDF-1.4 example')
        (source / 'result.json').write_text(json.dumps(record(
            [dict(type='file', path='assets/angebot entwurf.pdf', title='Angebot')], visibility='team')))
        self.app.refresh()
        url = self.url()
        status, body, headers = self.get(url)
        self.assertEqual((200, b'%PDF-1.4 example'), (status, body))
        self.assertEqual('application/pdf', headers['Content-Type'])
        self.assertIn("filename*=UTF-8''angebot%20entwurf.pdf", headers['Content-Disposition'])
        (source / 'assets' / 'page.html').write_text('<script>x</script>')
        (source / 'result.json').write_text(json.dumps(record(
            [dict(type='file', path='assets/page.html')], visibility='team')))
        self.app.refresh()
        self.assertEqual(404, self.get(url)[0])  # HTML is never an attachment, and the old link is gone

    def test_symlink_swap_and_direct_path_probes_do_not_serve_files(self):
        original = self.url()
        image = self.root / 'team' / 'assets' / 'result.png'
        image.unlink()
        image.symlink_to(self.root / 'private' / 'assets' / 'result.png')
        self.assertEqual(404, self.get(original)[0])
        self.assertEqual(404, self.get('/api/attachments/../../private/assets/result.png?scope=team')[0])
        self.assertEqual(404, self.get('/api/attachments/%2e%2e%2fprivate.png?scope=team')[0])
