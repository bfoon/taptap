"""Portal Studio's Emergency SOS block — for EasyHotSpot boxes with the Community emergency module.

The renderer draws it from what the box gives (window.EHS_SOS, /sos/api/portal) and marks the page so the box leaves
out its own SOS button; where no box answers, nothing is drawn."""
import json
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from core.studio_presets import portal_gallery, portal_template

STUDIO = Path(settings.BASE_DIR) / 'static' / 'studio'


class SosBlockTests(SimpleTestCase):
    def setUp(self):
        self.render = (STUDIO / 'portal-render.js').read_text(encoding='utf-8')
        self.editor = (STUDIO / 'portal-editor.js').read_text(encoding='utf-8')

    def test_the_editor_offers_it_with_its_settings(self):
        self.assertIn("sos: { n: 'Emergency SOS'", self.editor)
        block = self.editor[self.editor.index("sos: { n: 'Emergency SOS'"):]
        block = block[:block.index("contact: { n: 'Contact'")]
        for k in ("'style'", "'numbers'", "'app'", "'web'", "'alert'", "'corner'", "'url'", "'fallback'"):
            self.assertIn(k, block)
        for style in ("card:", "strip:", "float:"):
            self.assertIn(style, block)
        self.assertIn('walled garden', block)

    def test_the_renderer_draws_it_from_the_box(self):
        r = self.render
        self.assertIn('B.sos = function', r)
        self.assertIn('global.EHS_SOS', r)                       # the box puts the details in the page
        self.assertIn("'/sos/api/portal'", r)                    # … or answers when asked
        self.assertIn("'/sos/pulse'", r)                         # the tiny file that says something changed
        self.assertIn("setAttribute('data-ehs-sos'", r)          # the box then hides its own button and banner
        self.assertIn('download="ehs-sos.apk"', r)
        self.assertIn("'tel:'", r)
        for css in ('.tp-sos{', '.tp-sos-btn{', '.tp-sos-strip{', '.tp-sos-pop{', '.tp-sos-bar{', '.tp-float.stack{'):
            self.assertIn(css, r)
        # TapTap's own page has no box to send people to: nothing is drawn there
        self.assertIn("ctx.mode === 'hosted' && !sosBase(b)", r)
        # only a plain web address is used as the box address
        self.assertIn("[^\\s\"'<>]+$/i.test(u)", r)

    def test_it_finds_the_box_behind_a_router(self):
        """A MikroTik run by a box shows a copy of the box's portal: the box tells the block where it is."""
        self.assertIn('global.EHS_SOS_BASE', self.render)

    def test_numbers_where_no_box_answers(self):
        """A router without a box: the block shows the numbers it was given, SOS calls the first one."""
        r = self.render
        self.assertIn('function sosFallback(b)', r)
        self.assertIn("url: 'tel:' + fb[0].number", r)
        self.assertIn('else if (!d) phoneOnly();', r)              # only when no box answered at all
        self.assertIn("else if (j && j.on === false) bar(null);", r)   # a box whose owner switched it off: nothing
        self.assertIn("!d.phone ? '<a class=\"tp-sos-web\"", r)   # no web app without a box

    def test_floating_only_when_asked(self):
        self.assertIn("b.type === 'sos' && b.style === 'float'", self.render)
        self.assertIn('blocks.filter(function (b) { if (!floating(b)) return true;', self.render)

    def test_pages_load_the_new_renderer(self):
        tpl = Path(settings.BASE_DIR) / 'templates' / 'core' / 'studio'
        for name in ('portal_editor.html', 'portal_public.html', 'portal_list.html'):
            found = re.search(r"portal-render\.js' %\}\?v=(\d+)", (tpl / name).read_text(encoding='utf-8'))
            self.assertTrue(found and int(found.group(1)) >= 14, name)     # 15: member login heal (core/member_heal.py)

    def test_the_safe_community_template(self):
        g = {t['key']: t for t in portal_gallery()}
        self.assertIn('safehaven', g)
        self.assertEqual(g['safehaven']['kind'], 'login')
        cfg = portal_template('safehaven', 'login')
        types = [b['type'] for b in cfg['blocks']]
        self.assertIn('sos', types)
        self.assertLess(types.index('voucher'), types.index('sos'))       # getting online comes first
        sos = cfg['blocks'][types.index('sos')]
        self.assertEqual((sos['style'], sos['alert'], sos['app']), ('card', True, True))

    def test_a_design_with_the_block_says_so_where_the_box_can_see_it(self):
        """The box looks for the block in the page TapTap sends it: compact JSON, as _export_html writes it."""
        from core.views_studio import _safe_json
        cfg = portal_template('safehaven', 'login')
        out = _safe_json(cfg)
        self.assertRegex(out, r'"type":"sos"')
        self.assertNotIn('<', out)
        json.loads(out.replace('$\\u0028', '$('))
        self.assertTrue(re.search(r'function wireSos\(root, blocks, ctx\)', self.render))


class SosGuideTests(SimpleTestCase):
    def test_the_help_guide(self):
        from core.help_guides import BY_SLUG
        g = BY_SLUG['emergency-sos']
        self.assertEqual(g['category'], 'portal')
        self.assertIn('Emergency SOS', ' '.join(s['body'] for s in g['steps']))
        for slug in g['related']:
            self.assertIn(slug, BY_SLUG)
