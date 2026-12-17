"""An EasyHotSpot box records where each login address leads (ehs-go=…); a real RouterOS never gets it."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core import login_addresses
from core.models import Business, Router


@override_settings(SITE_URL='https://taptapnetwork.com')
class BoxTargetsTests(TestCase):
    def setUp(self):
        u = User.objects.create_user('o', 'o@x.gm', 'pw')
        self.biz = Business.objects.create(user=u, business_name='Shop', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='TapTap K', ip_address='', connection_mode='agent')

    def _script(self, box):
        with mock.patch.object(login_addresses, 'alias_map', return_value={'buy.wifi': 'https://taptapnetwork.com/p/a/k1/'}), \
                mock.patch('core.ehs_designs.is_box', return_value=box), \
                mock.patch.object(login_addresses, 'check_name', return_value={'ok': True}):
            self.biz.login_addresses.create(name='buy.wifi', destination='online')
            return login_addresses.routeros_script(self.biz, self.router)

    def test_a_box_gets_where_the_name_leads(self):
        self.assertIn('ehs-go="https://taptapnetwork.com/p/a/k1/"', self._script(True))

    def test_a_mikrotik_never_does(self):
        self.assertNotIn('ehs-go', self._script(False))
