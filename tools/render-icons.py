"""Render the editable Cuntrol SVG mark using GdkPixbuf's SVG loader."""

from pathlib import Path

import gi

gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf


web = Path(__file__).resolve().parents[1] / 'worksignal' / 'web'
for size in (192, 512):
    icon = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(web / 'icon.svg'), size, size, True)
    icon.savev(str(web / f'icon-{size}.png'), 'png', [], [])
