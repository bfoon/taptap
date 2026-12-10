"""EasyHotSpot "Print near you": the Portal Studio block and the secure GPS helper page."""
from pathlib import Path

from django.conf import settings
from django.test import TestCase


class GpsHelperTests(TestCase):
    def test_it_sends_the_phone_back_to_a_box_on_its_own_wifi(self):
        r = self.client.get('/p/gps/', {'back': 'http://10.5.50.1/print/find/'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'navigator.geolocation')
        self.assertContains(r, '"http://10.5.50.1/print/find/"')
        self.assertContains(r, '#gps=')                       # the position travels in the fragment: never to a server
        self.assertEqual(r['Cache-Control'], 'no-store')

    def test_it_is_not_an_open_redirect(self):
        for back in ('https://evil.example/print/find/', 'http://8.8.8.8/', 'javascript:alert(1)', '',
                     'http://user@10.0.0.1/', 'http://10.0.0.1/#x'):
            self.assertEqual(self.client.get('/p/gps/', {'back': back}).status_code, 400, back)

    def test_a_portal_page_called_gps_does_not_shadow_it(self):
        self.assertEqual(self.client.get('/p/gps/').status_code, 400)


class PrintBlockTests(TestCase):
    def test_renderer_and_editor_know_the_block(self):
        base = Path(settings.BASE_DIR) / 'static' / 'studio'
        render = (base / 'portal-render.js').read_text(encoding='utf-8')
        editor = (base / 'portal-editor.js').read_text(encoding='utf-8')
        self.assertIn('B.print = function', render)
        self.assertIn("'/print/find/'", render)
        self.assertIn('.tp-print{', render)
        self.assertIn("print: { n: 'Print near you'", editor)
