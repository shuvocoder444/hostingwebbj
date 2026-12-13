import base64
import hashlib
import hmac
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from decimal import Decimal
from django.core.management import call_command
from django.test import TestCase

from core.exceptions import ProvisioningError
from core.models import SiteSetting
from hosting.drivers.factory import get_driver
from hosting.drivers.products_reseller import ProductsResellerDriver, encode_php_form
from hosting.models import HostingPackage, Server, ServerDriver


class ProductsResellerDriverTests(TestCase):
    """Tests for Hosting Oxygen / ProductsReseller API driver."""

    def setUp(self):
        self.driver = ProductsResellerDriver(
            host='panel.hostingoxygen.com',
            port=443,
            username='email@example.com',
            api_token='1234567890QWERTYUIOPASDFGHJKLZXCVBNM',
            use_ssl=True,
        )

    def test_hmac_token_matches_php_formula(self):
        fixed_utc = datetime(2026, 12, 13, 15, 30, 0, tzinfo=timezone.utc)
        expected_hex = hmac.new(
            b'email@example.com:26-12-13 15',
            b'1234567890QWERTYUIOPASDFGHJKLZXCVBNM',
            hashlib.sha256,
        ).hexdigest()
        expected_token = base64.b64encode(expected_hex.encode('utf-8')).decode('ascii')

        self.assertEqual(self.driver._generate_token(now=fixed_utc), expected_token)

    def test_encode_php_form_nested_params(self):
        pairs = encode_php_form({
            'cycle': 'monthly',
            'nsprefix': ['ns1', 'ns2'],
            'fields': {'ciuser': 'cloudinituser'},
            'configurations': {'ram': '4GB'},
        })
        self.assertEqual(pairs, [
            ('cycle', 'monthly'),
            ('nsprefix[0]', 'ns1'),
            ('nsprefix[1]', 'ns2'),
            ('fields[ciuser]', 'cloudinituser'),
            ('configurations[ram]', '4GB'),
        ])

    def test_create_account_posts_expected_payload(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'status': 'success', 'serviceid': 42}

        with patch.object(self.driver._session, 'request', return_value=mock_resp) as mock_req:
            res = self.driver.create_account(
                domain='example.com',
                username='testuser',
                password='testpassword',
                package_name='1',
                email='client@example.com',
                cycle='annual',
                nsprefix=['ns1', 'ns2'],
                fields={'ciuser': 'cloudinituser'},
            )

        self.assertTrue(res['success'])
        self.assertEqual(res['data']['serviceid'], 42)
        mock_req.assert_called_once()
        method, url = mock_req.call_args[0]
        self.assertEqual(method, 'POST')
        self.assertEqual(
            url,
            'https://panel.hostingoxygen.com/modules/addons/ProductsReseller/api/index.php/order/products/1',
        )
        sent_data = dict(mock_req.call_args.kwargs['data'])
        self.assertEqual(sent_data['cycle'], 'annually')
        self.assertEqual(sent_data['hostname'], 'example.com')
        self.assertEqual(sent_data['username'], 'testuser')
        self.assertEqual(sent_data['nsprefix[0]'], 'ns1')
        self.assertEqual(sent_data['fields[ciuser]'], 'cloudinituser')

    def test_create_account_raises_provisioning_error_on_api_error(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_resp.json.return_value = {'error': 'IP not whitelisted'}

        with patch.object(self.driver._session, 'request', return_value=mock_resp):
            with self.assertRaises(ProvisioningError) as ctx:
                self.driver.create_account(
                    domain='example.com',
                    username='testuser',
                    password='testpassword',
                    package_name='1',
                    email='client@example.com',
                )
        self.assertIn('IP not whitelisted', str(ctx.exception))

    def test_factory_returns_products_reseller_driver(self):
        server = Server(
            name='HostingOxygen-Reseller',
            hostname='panel.hostingoxygen.com',
            ip_address='141.95.34.163',
            port=443,
            driver=ServerDriver.PRODUCTS_RESELLER,
            api_username='kobir6562@gmail.com',
        )
        server.set_api_token('test-secret-key')
        server.save()

        driver = get_driver(server)
        self.assertIsInstance(driver, ProductsResellerDriver)
        self.assertEqual(driver.username, 'kobir6562@gmail.com')
        self.assertEqual(driver.api_token, 'test-secret-key')

    def test_import_reseller_packages_command(self):
        server = Server.objects.create(
            name='HostingOxygen-Reseller',
            hostname='panel.hostingoxygen.com',
            ip_address='141.95.34.163',
            port=443,
            driver=ServerDriver.PRODUCTS_RESELLER,
            api_username='kobir6562@gmail.com',
        )
        server.set_api_token('test-secret-key')
        server.save()

        sample_products = [
            {
                'id': '1',
                'name': 'Oxygen Starter VPS',
                'description': '2 vCPU / 4GB RAM',
                'pricing': {'monthly': '5.00', 'annually': '50.00'},
            }
        ]
        with patch.object(ProductsResellerDriver, 'list_packages', return_value=sample_products):
            call_command('import_reseller_packages', '--rate', '120')

        pkg = HostingPackage.objects.get(server=server, panel_package_name='1')
        self.assertEqual(pkg.name, 'Oxygen Starter VPS')
        self.assertEqual(str(pkg.monthly_price), '600.00')
        self.assertEqual(str(pkg.annual_price), '6000.00')

    def test_package_global_and_override_markup_percent(self):
        setting = SiteSetting.get_settings()
        setting.package_markup_percent = Decimal('20.00')
        setting.save()

        server = Server.objects.create(
            name='Markup-Test-Server',
            hostname='panel.hostingoxygen.com',
            ip_address='141.95.34.163',
            port=443,
            driver=ServerDriver.PRODUCTS_RESELLER,
            api_username='kobir6562@gmail.com',
        )
        server.set_api_token('test-secret-key')
        server.save()

        pkg = HostingPackage.objects.create(
            name='Markup Test Plan',
            server=server,
            panel_package_name='1',
            disk_quota_mb=1024,
            bandwidth_mb=10240,
            monthly_price=Decimal('500.00'),
            annual_price=Decimal('5000.00'),
        )
        self.assertEqual(pkg.sell_monthly_price, Decimal('600.00'))
        self.assertEqual(pkg.sell_annual_price, Decimal('6000.00'))
        self.assertEqual(pkg.get_cycle_sell_price('monthly'), Decimal('600.00'))

        # Per-package override takes precedence over global 20%
        pkg.markup_percent = Decimal('50.00')
        pkg.save()
        self.assertEqual(pkg.sell_monthly_price, Decimal('750.00'))
        self.assertEqual(pkg.get_cycle_sell_price('annual'), Decimal('7500.00'))
