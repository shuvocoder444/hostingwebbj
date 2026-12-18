"""
Import products from a Hosting Oxygen (ProductsReseller) Server into HostingPackage.

Usage:
    python manage.py import_reseller_packages
    python manage.py import_reseller_packages --rate 120 --server HostingOxygen-Reseller
"""
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError

from hosting.drivers.factory import get_driver
from hosting.models import HostingPackage, Server, ServerDriver


def _to_decimal(val, rate: Decimal) -> Decimal | None:
    if val in (None, '', '-1', '-1.00'):
        return None
    try:
        num = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    if num < 0:
        return None
    return (num * rate).quantize(Decimal('0.01'))


class Command(BaseCommand):
    help = 'Import hosting/reseller products from a ProductsReseller server into HostingPackage.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--server',
            default='HostingOxygen-Reseller',
            help='Server name or hostname to import from (default: HostingOxygen-Reseller).',
        )
        parser.add_argument(
            '--rate',
            default=None,
            help='Currency multiplier from USD to BDT (defaults to SiteSetting.bdt_per_usd).',
        )
        parser.add_argument(
            '--inactive',
            action='store_true',
            help='Import packages as inactive so you can review pricing before publishing.',
        )

    def handle(self, *args, **options):
        server_ref = options['server']
        if options['rate'] is None:
            from core.models import SiteSetting
            rate = Decimal(str(getattr(SiteSetting.get_settings(), 'bdt_per_usd', '127.00') or '127.00'))
        else:
            try:
                rate = Decimal(str(options['rate']))
            except InvalidOperation as exc:
                raise CommandError(f"Invalid --rate value: {exc}") from exc

        server = (
            Server.objects.filter(driver=ServerDriver.PRODUCTS_RESELLER, name=server_ref).first()
            or Server.objects.filter(driver=ServerDriver.PRODUCTS_RESELLER, hostname=server_ref).first()
            or Server.objects.filter(driver=ServerDriver.PRODUCTS_RESELLER, is_active=True).first()
        )
        if not server:
            raise CommandError("No ProductsReseller server found in database.")

        driver = get_driver(server)
        products = driver.list_packages()
        if not products:
            self.stdout.write(self.style.WARNING("No products returned by ProductsReseller API."))
            return

        created_count = 0
        updated_count = 0

        for idx, prod in enumerate(products, start=1):
            if not isinstance(prod, dict):
                continue
            prod_id = str(prod.get('id') or prod.get('pid') or prod.get('product_id') or idx).strip()
            base_name = str(prod.get('name') or prod.get('title') or f"Reseller Plan #{prod_id}").strip()[:100]
            name = base_name
            conflict = HostingPackage.objects.filter(name=name).exclude(
                server=server, panel_package_name=prod_id
            ).exists()
            if conflict:
                suffix = f" (#{prod_id})"
                name = f"{base_name[:100 - len(suffix)]}{suffix}"

            raw_pricing = prod.get('pricing')
            if isinstance(raw_pricing, dict) and isinstance(raw_pricing.get('productregister'), dict):
                pricing = raw_pricing['productregister']
            elif isinstance(raw_pricing, dict):
                pricing = raw_pricing
            else:
                pricing = prod

            monthly = _to_decimal(pricing.get('monthly'), rate) or Decimal('0.00')
            quarterly = _to_decimal(pricing.get('quarterly'), rate)
            semi_annual = _to_decimal(pricing.get('semiannually') or pricing.get('semi_annual'), rate)
            annual = _to_decimal(pricing.get('annually') or pricing.get('annual'), rate)
            biennial = _to_decimal(pricing.get('biennially') or pricing.get('biennial'), rate)
            triennial = _to_decimal(pricing.get('triennially') or pricing.get('triennial'), rate)

            _, created = HostingPackage.objects.update_or_create(
                panel_package_name=prod_id,
                server=server,
                defaults={
                    'name': name,
                    'description': str(prod.get('description') or ''),
                    'disk_quota_mb': 0,
                    'bandwidth_mb': 0,
                    'monthly_price': monthly,
                    'quarterly_price': quarterly,
                    'semi_annual_price': semi_annual,
                    'annual_price': annual,
                    'biennial_price': biennial,
                    'triennial_price': triennial,
                    'is_active': not options['inactive'],
                },
            )
            if created:
                created_count += 1
            else:
                updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Imported ProductsReseller packages from '{server.name}': "
                f"{created_count} created, {updated_count} updated."
            )
        )
