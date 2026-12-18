"""
Custom Admin Control Center Views
===================================
Provides comprehensive, unified management for:
- WHM & Provisioning Servers
- Domain Registrar APIs & TLD Pricing
- Hosting Packages & Real-Time WHM Synchronization
- Client Hosting Accounts (Provision, Suspend, Unsuspend, Terminate)
- Registered Domains
- Invoices & Billing Automation
- Clients & Wallet Credit Management
"""
import logging
import os
import re
import secrets
import time
import uuid
from datetime import datetime
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify

from accounts.models import ClientProfile
from billing.models import (
    Coupon,
    Gateway,
    Invoice,
    InvoiceItem,
    Transaction,
)
from core.models import SiteSetting
from domains.drivers.factory import get_registrar_driver
from domains.models import Domain, DomainRegistrar, RegistrarType, TLDPricing
from domains.services import DomainService
from hosting.drivers.factory import get_driver
from hosting.models import (
    BillingCycle,
    HostingAccount,
    HostingPackage,
    PackageCategory,
    Server,
    ServerDriver,
)
from hosting.services import ProvisioningService
from hosting.tasks import provision_hosting_account
from tickets.models import Department, Ticket, TicketMessage

User = get_user_model()
logger = logging.getLogger('admin_dashboard')


def is_staff_or_admin(user) -> bool:
    """Helper to verify if authenticated user has administrative privileges."""
    if not user.is_authenticated:
        return False
    return user.is_staff or user.is_superuser or getattr(user, 'role', '') == 'admin'


# ─── MAIN ADMIN DASHBOARD VIEW ────────────────────────────────────────────────

def admin_dashboard_view(request):
    """
    Unified Single-Page Tabbed Administration Portal.
    Renders all live operational infrastructure and records.
    """
    if not request.user.is_authenticated:
        return redirect(f'/login/?next={request.path}')

    if not is_staff_or_admin(request.user):
        messages.error(request, "Access restricted. Staff or Administrator privileges required.")
        return redirect('dashboard')

    # 1. Connected Servers & Statistics (Computed in 1 Single Query via Annotate)
    from django.db.models import Count
    servers_qs = Server.objects.annotate(
        active_accts=Count('accounts', filter=Q(accounts__status=HostingAccount.Status.ACTIVE)),
        pending_accts=Count('accounts', filter=Q(accounts__status=HostingAccount.Status.PENDING)),
        total_accts=Count('accounts')
    ).order_by('-is_active', 'name')

    servers_list = [
        {
            'id': s.id,
            'name': s.name,
            'hostname': s.hostname,
            'ip_address': s.ip_address,
            'port': s.port,
            'driver': s.driver,
            'api_username': s.api_username,
            'is_active': s.is_active,
            'max_accounts': s.max_accounts,
            'active_accts': s.active_accts,
            'pending_accts': s.pending_accts,
            'total_accts': s.total_accts,
        }
        for s in servers_qs
    ]

    # 2. Domain Registrars & TLD Pricing
    registrars = list(DomainRegistrar.objects.all().order_by('-is_default', 'name'))
    tld_prices = list(TLDPricing.objects.all().order_by('tld'))

    AVAILABLE_TARGET_PAGES = [
        ('home', 'Home Page'),
        ('cart', 'Cart / Domain Search Page'),
        ('usa', 'USA Hosting Page'),
        ('singapore', 'Singapore Hosting Page'),
        ('germany', 'Germany Hosting Page'),
        ('finland', 'Finland Hosting Page'),
        ('bdix', 'BDIX Hosting Page'),
        ('vps', 'VPS Hosting Page'),
        ('turbo', 'Turbo Cloud Page'),
        ('premium', 'Premium Business Page'),
        ('reseller', 'Reseller Hosting Page'),
    ]

    # 3. Hosting Packages & Categories
    packages = list(HostingPackage.objects.select_related('server', 'category').prefetch_related('categories', 'accounts').all().order_by('sort_order', 'monthly_price'))
    package_categories = list(PackageCategory.objects.prefetch_related('packages').all().order_by('sort_order', 'name'))

    # 4. Operations: Hosting Accounts
    hosting_accounts = list(HostingAccount.objects.select_related('user', 'server', 'package').all().order_by('-created_at'))

    # 5. Operations: Registered Domains
    domains = list(Domain.objects.select_related('user', 'registrar').all().order_by('-created_at'))

    # 6. Operations: Invoices & Transactions (Prefetched to eliminate N+1 on items/transactions)
    invoices = list(Invoice.objects.select_related('user', 'hosting_account', 'domain').prefetch_related('items', 'transactions').all().order_by('-issued_date', '-created_at'))
    recent_transactions = list(Transaction.objects.select_related('user', 'invoice').all().order_by('-created_at')[:15])

    # 7. Clients & Wallets
    clients = list(User.objects.filter(
        Q(role='client') | Q(role=User.Role.CLIENT) | Q(is_staff=False, is_superuser=False)
    ).distinct().select_related('profile').order_by('-date_joined'))
    if not clients:
        # Fallback to non-superuser users
        clients = list(User.objects.filter(is_superuser=False).select_related('profile').order_by('-date_joined'))

    # 8. High-Level KPI Calculations (In-memory from loaded querysets: 0 extra queries!)
    active_accounts_count = sum(1 for a in hosting_accounts if a.status == HostingAccount.Status.ACTIVE)
    pending_accounts_count = sum(1 for a in hosting_accounts if a.status == HostingAccount.Status.PENDING)
    suspended_accounts_count = sum(1 for a in hosting_accounts if a.status == HostingAccount.Status.SUSPENDED)

    active_domains_count = sum(1 for d in domains if d.status == Domain.Status.ACTIVE)
    pending_domains_count = sum(1 for d in domains if d.status == Domain.Status.PENDING)

    total_clients_count = len(clients)
    total_servers_count = len(servers_list)

    # Revenue metrics (Computed in 1 single aggregated pass)
    monthly_revenue = sum(inv.total for inv in invoices if inv.status == Invoice.Status.PAID)
    unpaid_revenue = sum(inv.total for inv in invoices if inv.status in (Invoice.Status.UNPAID, Invoice.Status.OVERDUE))
    pending_invoices_count = sum(1 for inv in invoices if inv.status == Invoice.Status.UNPAID)

    # 9. Support Tickets & Coupons
    support_tickets = list(Ticket.objects.select_related('user', 'department', 'hosting_account', 'domain').prefetch_related('messages').all().order_by('-last_reply_at'))
    open_tickets_count = sum(1 for t in support_tickets if t.status != Ticket.Status.CLOSED)
    pending_staff_reply_count = sum(1 for t in support_tickets if t.status in (Ticket.Status.OPEN, Ticket.Status.CUSTOMER_REPLY))
    coupons = list(Coupon.objects.all().order_by('-created_at'))
    departments = list(Department.objects.all().order_by('order', 'name'))

    context = {
        'admin_user': request.user,
        'servers': servers_list,
        'registrars': registrars,
        'registrar_driver_choices': RegistrarType.choices,
        'tld_prices': tld_prices,
        'packages': packages,
        'package_categories': package_categories,
        'target_page_choices': HostingPackage.TargetPage.choices,
        'available_target_pages': AVAILABLE_TARGET_PAGES,
        'hosting_accounts': hosting_accounts,
        'domains': domains,
        'invoices': invoices,
        'recent_transactions': recent_transactions,
        'clients': clients,

        # Metrics
        'active_accounts_count': active_accounts_count,
        'pending_accounts_count': pending_accounts_count,
        'suspended_accounts_count': suspended_accounts_count,
        'active_domains_count': active_domains_count,
        'pending_domains_count': pending_domains_count,
        'total_clients_count': total_clients_count,
        'total_servers_count': total_servers_count,
        'monthly_revenue': monthly_revenue,
        'unpaid_revenue': unpaid_revenue,
        'pending_invoices_count': pending_invoices_count,

        # Tickets & Promo Codes
        'support_tickets': support_tickets,
        'open_tickets_count': open_tickets_count,
        'pending_staff_reply_count': pending_staff_reply_count,
        'coupons': coupons,
        'departments': departments,

        # Site & SEO Settings
        'site_settings': SiteSetting.get_settings(),
    }
    return render(request, 'admin_dashboard.html', context)


# ─── AJAX DIAGNOSTIC & API ENDPOINTS ──────────────────────────────────────────

def admin_test_server_view(request, server_id):
    """
    Live test connection to a WHM/CyberPanel server.
    Returns JSON response with diagnostics.
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        return JsonResponse({'success': False, 'message': 'Admin authentication required.'}, status=401)

    server = get_object_or_404(Server, id=server_id)
    try:
        driver = get_driver(server)
        if hasattr(driver, 'test_connection'):
            res = driver.test_connection()
            return JsonResponse(res)
        return JsonResponse({
            'success': True,
            'message': f"Connection to '{server.name}' ({server.hostname}) was verified."
        })
    except Exception as exc:
        return JsonResponse({
            'success': False,
            'message': f"Connection ping returned: {exc!s}"
        })


def admin_whm_packages_api(request, server_id):
    """
    Live fetch packages configured on a WHM server.
    Returns JSON response with package names, quotas, and bandwidth limits.
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        return JsonResponse({'success': False, 'message': 'Admin authentication required.'}, status=401)

    server = get_object_or_404(Server, id=server_id)
    try:
        driver = get_driver(server)
        packages = driver.list_packages()
        return JsonResponse({
            'success': True,
            'server_name': server.name,
            'server_id': str(server.id),
            'packages': packages,
            'count': len(packages),
        })
    except Exception as exc:
        logger.exception("Error fetching WHM packages for server %s: %s", server.name, exc)
        return JsonResponse({
            'success': False,
            'message': f"Failed to fetch packages from WHM server '{server.name}': {exc!s}",
            'packages': [],
        })


def admin_check_registrar_balance_view(request, registrar_id):
    """
    Live balance check from wholesale registrar API (ResellerClub/Namecheap).
    Returns JSON response.
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        return JsonResponse({'success': False, 'message': 'Admin authentication required.'}, status=401)

    registrar = get_object_or_404(DomainRegistrar, id=registrar_id)
    try:
        driver = get_registrar_driver(registrar)
        balance_info = driver.get_account_balance()
        return JsonResponse({
            'success': True,
            'balance': balance_info.get('balance', '0.00'),
            'currency': balance_info.get('currency', 'USD'),
            'message': f"Registrar account balance: {balance_info.get('currency', 'USD')} {balance_info.get('balance', '0.00')}"
        })
    except Exception as exc:
        return JsonResponse({
            'success': False,
            'message': f"Failed to query {registrar.name}: {exc!s}"
        })


def admin_client_details_api(request, client_id):
    """
    Fetch comprehensive WHMCS-style profile details for a client:
    - User Info & Profile (name, email, phone, company, address, credit)
    - Hosting Accounts list
    - Domains list
    - Invoices list
    - Transactions list
    - Financial summaries
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        return JsonResponse({'success': False, 'message': 'Admin authentication required.'}, status=401)

    client = get_object_or_404(User.objects.select_related('profile'), id=client_id)
    profile = getattr(client, 'profile', None)

    # 1. Hosting Accounts
    hosting_qs = HostingAccount.objects.filter(user=client).select_related('server', 'package').order_by('-created_at')
    hosting_list = [{
        'id': str(h.id),
        'domain': h.domain,
        'username': h.username,
        'package_name': h.package.name if h.package else '—',
        'server_name': h.server.name if h.server else '—',
        'status': h.status,
        'billing_cycle': h.get_billing_cycle_display(),
        'next_due_date': h.next_due_date.strftime('%Y-%m-%d') if h.next_due_date else None,
        'amount': str(h.amount or '0.00'),
        'created_at': h.created_at.strftime('%Y-%m-%d') if h.created_at else None,
    } for h in hosting_qs]

    # 2. Domains
    domains_qs = Domain.objects.filter(user=client).select_related('registrar').order_by('-created_at')
    domains_list = [{
        'id': str(d.id),
        'domain_name': d.domain_name,
        'registrar_name': d.registrar.name if d.registrar else 'Default Registrar',
        'status': d.status,
        'registration_date': d.registration_date.strftime('%Y-%m-%d') if d.registration_date else None,
        'expiry_date': d.expiry_date.strftime('%Y-%m-%d') if d.expiry_date else None,
        'next_due_date': d.next_due_date.strftime('%Y-%m-%d') if d.next_due_date else None,
        'auto_renew': bool(d.auto_renew),
        'registration_years': d.registration_years,
    } for d in domains_qs]

    # 3. Invoices
    invoices_qs = Invoice.objects.filter(user=client).order_by('-issued_date', '-created_at')
    invoices_list = [{
        'id': str(inv.id),
        'invoice_number': inv.invoice_number,
        'invoice_type': inv.get_invoice_type_display(),
        'total': str(inv.total),
        'status': inv.status,
        'issued_date': inv.issued_date.strftime('%Y-%m-%d') if inv.issued_date else None,
        'due_date': inv.due_date.strftime('%Y-%m-%d') if inv.due_date else None,
        'paid_at': inv.paid_at.strftime('%Y-%m-%d %H:%M') if inv.paid_at else None,
    } for inv in invoices_qs]

    # 4. Transactions
    txns_qs = Transaction.objects.filter(user=client).select_related('invoice').order_by('-created_at')[:20]
    txns_list = [{
        'id': str(t.id),
        'invoice_number': t.invoice.invoice_number if t.invoice else '—',
        'gateway': t.get_gateway_display() if hasattr(t, 'get_gateway_display') else t.gateway,
        'status': t.status,
        'gateway_transaction_id': t.gateway_transaction_id or '—',
        'amount': str(t.amount),
        'created_at': t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else None,
    } for t in txns_qs]

    total_spent = invoices_qs.filter(status=Invoice.Status.PAID).aggregate(Sum('total'))['total__sum'] or Decimal('0.00')

    return JsonResponse({
        'success': True,
        'client': {
            'id': str(client.id),
            'email': client.email,
            'first_name': client.first_name,
            'last_name': client.last_name,
            'full_name': client.get_full_name() or client.email,
            'role': client.role,
            'is_active': client.is_active,
            'date_joined': client.date_joined.strftime('%Y-%m-%d') if client.date_joined else None,
            'last_login': client.last_login.strftime('%Y-%m-%d %H:%M') if client.last_login else None,
            'phone': profile.phone if profile else '',
            'company_name': profile.company_name if profile else '',
            'address_line1': profile.address_line1 if profile else '',
            'address_line2': profile.address_line2 if profile else '',
            'city': profile.city if profile else '',
            'state': profile.state if profile else '',
            'country': profile.country if profile else 'BD',
            'postal_code': profile.postal_code if profile else '',
            'credit_balance': str(profile.credit_balance if profile else '0.00'),
            'currency': profile.currency if profile else 'BDT',
        },
        'stats': {
            'total_spent': str(total_spent),
            'hosting_count': len(hosting_list),
            'domains_count': len(domains_list),
            'invoices_count': len(invoices_list),
            'active_services': sum(1 for h in hosting_list if h['status'] == 'active'),
            'active_domains': sum(1 for d in domains_list if d['status'] == 'active'),
        },
        'hosting_accounts': hosting_list,
        'domains': domains_list,
        'invoices': invoices_list,
        'transactions': txns_list,
    })


def admin_login_as_client_view(request, client_id):
    """
    Allow administrator to securely log in as a specific client (WHMCS 'Login as Client' feature).
    Redirects directly to client dashboard.
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        messages.error(request, "Administrator privileges required to perform client impersonation.")
        return redirect('admin_dashboard')

    client = get_object_or_404(User, id=client_id)
    from django.contrib.auth import login as auth_login
    auth_login(request, client)
    messages.success(request, f"Logged in as client: {client.get_full_name() or client.email} ({client.email})")
    return redirect('dashboard')



ACTION_TAB_MAP = {
    'add_server': 'servers',
    'edit_server': 'servers',
    'delete_server': 'servers',
    'add_registrar': 'registrars',
    'edit_registrar': 'registrars',
    'delete_registrar': 'registrars',

    'add_tld': 'tlds',
    'save_tld': 'tlds',
    'edit_tld': 'tlds',
    'delete_tld': 'tlds',
    'seed_bdwebs_tlds': 'tlds',
    'seed_tlds': 'tlds',
    'sync_whm_packages': 'packages',
    'update_package_markup': 'packages',
    'add_package': 'packages',
    'edit_package': 'packages',
    'delete_package': 'packages',
    'add_package_category': 'packages',
    'edit_package_category': 'packages',
    'delete_package_category': 'packages',
    'create_hosting_account': 'accounts',
    'edit_hosting_account': 'accounts',
    'account_action': 'accounts',
    'hosting_account_action': 'accounts',
    'delete_hosting_account': 'accounts',
    'sync_whm_accounts': 'accounts',
    'add_domain_order': 'domains',
    'edit_domain': 'domains',
    'domain_action': 'domains',
    'delete_domain': 'domains',
    'sync_registrar_domains': 'domains',
    'create_invoice': 'invoices',
    'invoice_action': 'invoices',
    'mark_invoice_paid': 'invoices',
    'delete_invoice': 'invoices',
    'cancel_invoice': 'invoices',
    'add_client': 'clients',
    'edit_client': 'clients',
    'delete_client': 'clients',
    'adjust_wallet': 'clients',
    'adjust_credit': 'clients',
    'update_site_settings': 'settings',
    'save_site_settings': 'settings',
    'save_settings': 'settings',
    'ticket_action': 'tickets',
    'add_coupon': 'settings',
    'delete_coupon': 'settings',
    'run_daily_automation': 'settings',
}


def redirect_to_admin_tab(action_type, request=None):
    """Redirect to the active admin tab preserving state."""
    target_tab = None
    if request:
        target_tab = request.POST.get('active_tab') or request.GET.get('tab')
    if not target_tab:
        target_tab = ACTION_TAB_MAP.get(action_type, 'overview')
    return redirect(f"/admin-dashboard/?tab={target_tab}")


# ─── ADMIN ACTIONS HANDLER ───────────────────────────────────────────────────

def admin_action_handler_view(request, action_type):
    """
    Central POST action handler for all admin operational buttons & modal forms.
    Redirects back to admin_dashboard with active tab query parameter and a flash message.
    """
    if not request.user.is_authenticated or not is_staff_or_admin(request.user):
        messages.error(request, "Unauthorized admin operation.")
        return redirect_to_admin_tab(action_type, request)

    if request.method != 'POST':
        return redirect_to_admin_tab(action_type, request)

    # ── 1a. ADD WHM / CPANEL SERVER ───────────────────────────────────────────
    if action_type == 'add_server':
        name = request.POST.get('name', '').strip()
        hostname = request.POST.get('hostname', '').strip()
        ip_address = request.POST.get('ip_address', '').strip() or '127.0.0.1'
        port = int(request.POST.get('port', 2087))
        driver = request.POST.get('driver', 'cpanel')
        api_username = request.POST.get('api_username', '').strip()
        api_token = request.POST.get('api_token', '').strip()
        max_accounts = int(request.POST.get('max_accounts', 500))
        is_active = request.POST.get('is_active', 'on') == 'on'
        nameserver_1 = request.POST.get('nameserver_1', '').strip()
        nameserver_2 = request.POST.get('nameserver_2', '').strip()

        if not name or not hostname or not api_username or not api_token:
            messages.error(request, "Server Name, Hostname, API Username, and API Token/Hash are required.")
            return redirect_to_admin_tab(action_type, request)

        server = Server(
            name=name,
            hostname=hostname,
            ip_address=ip_address,
            port=port,
            driver=driver,
            api_username=api_username,
            max_accounts=max_accounts,
            is_active=is_active,
            nameserver_1=nameserver_1,
            nameserver_2=nameserver_2,
        )
        server.set_api_token(api_token)
        server.save()
        messages.success(request, f"WHM Server '{name}' ({hostname}) added successfully with encrypted credentials!")

    # ── 1b. EDIT WHM SERVER ───────────────────────────────────────────────────
    elif action_type == 'edit_server':
        server_id = request.POST.get('server_id')
        server = get_object_or_404(Server, id=server_id)
        server.name = request.POST.get('name', server.name).strip()
        server.hostname = request.POST.get('hostname', server.hostname).strip()
        server.ip_address = request.POST.get('ip_address', server.ip_address).strip()
        server.port = int(request.POST.get('port', server.port))
        server.driver = request.POST.get('driver', server.driver)
        server.api_username = request.POST.get('api_username', server.api_username).strip()
        server.is_active = request.POST.get('is_active') == 'on' or request.POST.get('is_active') == 'true'

        new_token = request.POST.get('api_token', '').strip()
        if new_token:
            server.set_api_token(new_token)

        server.save()
        messages.success(request, f"Server '{server.name}' updated successfully.")

    # ── 1c. DELETE SERVER ─────────────────────────────────────────────────────
    elif action_type == 'delete_server':
        server_id = request.POST.get('server_id')
        server = get_object_or_404(Server, id=server_id)
        server_name = server.name
        # Clean up attached accounts & packages safely
        server.accounts.all().delete()
        server.packages.all().delete()
        server.delete()
        messages.success(request, f"Server '{server_name}' and associated records deleted successfully.")


    # ── 2a. ADD DOMAIN REGISTRAR ──────────────────────────────────────────────
    elif action_type == 'add_registrar':
        name = request.POST.get('name', '').strip()
        reg_type = request.POST.get('registrar_type') or request.POST.get('driver', 'bdwebs')
        api_user = request.POST.get('api_user', '').strip()
        api_key = request.POST.get('api_key', '').strip()
        api_endpoint = request.POST.get('api_endpoint', '').strip()
        is_sandbox = request.POST.get('sandbox_mode') == 'on' or request.POST.get('is_sandbox') == 'on'
        is_default = request.POST.get('is_default') == 'on'

        if not name or not api_key:
            messages.error(request, "Registrar Name and API Key are required.")
            return redirect_to_admin_tab(action_type, request)

        if is_default:
            DomainRegistrar.objects.update(is_default=False)

        registrar = DomainRegistrar(
            name=name,
            driver=reg_type,
            api_user=api_user,
            is_sandbox=is_sandbox,
            is_default=is_default,
            is_active=True,
            extra_config={'api_endpoint': api_endpoint or 'https://cp.bdwebs.com/modules/addons/DomainsReseller/api/index.php'}
        )
        registrar.set_api_key(api_key)
        registrar.save()
        messages.success(request, f"Registrar '{name}' added successfully with encrypted credentials!")

    # ── 2b. EDIT REGISTRAR ────────────────────────────────────────────────────
    elif action_type == 'edit_registrar':
        registrar_id = request.POST.get('registrar_id')
        reg = get_object_or_404(DomainRegistrar, id=registrar_id)
        reg.name = request.POST.get('name', reg.name).strip()
        reg.driver = request.POST.get('registrar_type') or request.POST.get('driver', reg.driver)
        reg.api_user = request.POST.get('api_user', reg.api_user).strip()
        endpoint_val = request.POST.get('api_endpoint', '').strip()
        if endpoint_val:
            reg.api_endpoint = endpoint_val
        reg.is_sandbox = request.POST.get('sandbox_mode') == 'on' or request.POST.get('is_sandbox') == 'on'
        reg.is_active = request.POST.get('is_active') == 'on' or request.POST.get('is_active') == 'true'
        is_def = request.POST.get('is_default') == 'on'
        if is_def and not reg.is_default:
            DomainRegistrar.objects.exclude(id=reg.id).update(is_default=False)
            reg.is_default = True
        elif not is_def:
            reg.is_default = False

        new_key = request.POST.get('api_key', '').strip()
        if new_key:
            reg.set_api_key(new_key)

        reg.save()
        messages.success(request, f"Registrar '{reg.name}' updated successfully.")

    # ── 2c. DELETE REGISTRAR ──────────────────────────────────────────────────
    elif action_type == 'delete_registrar':
        registrar_id = request.POST.get('registrar_id')
        reg = get_object_or_404(DomainRegistrar, id=registrar_id)
        reg_name = reg.name
        Domain.objects.filter(registrar=reg).update(registrar=None)
        TLDPricing.objects.filter(registrar=reg).update(registrar=None)
        reg.delete()
        messages.success(request, f"Registrar '{reg_name}' deleted successfully.")



    # ── 3a. ADD / SAVE TLD PRICING ────────────────────────────────────────────
    elif action_type in ('add_tld', 'save_tld'):
        tld = request.POST.get('tld', '').strip().lower()
        if not tld.startswith('.'):
            tld = '.' + tld
        register_price = Decimal(request.POST.get('register_price', '0.00'))
        renew_price = Decimal(request.POST.get('renew_price', '0.00'))
        transfer_price = Decimal(request.POST.get('transfer_price', str(register_price)))
        is_active = request.POST.get('is_active', 'on') == 'on'
        registrar_id = request.POST.get('registrar_id')

        reg_obj = None
        if registrar_id and registrar_id != 'none':
            reg_obj = DomainRegistrar.objects.filter(id=registrar_id).first()
        if not reg_obj:
            reg_obj = DomainRegistrar.objects.filter(is_default=True).first() or DomainRegistrar.objects.filter(is_active=True).first()

        TLDPricing.objects.update_or_create(
            tld=tld,
            defaults={
                'registrar': reg_obj,
                'register_price': register_price,
                'renew_price': renew_price,
                'transfer_price': transfer_price,
                'currency': 'BDT',
                'is_active': is_active,
            }
        )
        reg_name = reg_obj.name if reg_obj else "Default"
        messages.success(request, f"TLD Pricing for '{tld}' saved (Reg: ৳{register_price}, Renew: ৳{renew_price}, Provider: {reg_name}).")

    # ── 3b. EDIT TLD PRICING ──────────────────────────────────────────────────
    elif action_type == 'edit_tld':
        tld_id = request.POST.get('tld_id')
        tld_obj = get_object_or_404(TLDPricing, id=tld_id)

        reg_val = request.POST.get('register_price', '').strip()
        renew_val = request.POST.get('renew_price', '').strip()
        trans_val = request.POST.get('transfer_price', '').strip()

        if reg_val:
            try:
                tld_obj.register_price = Decimal(reg_val)
            except Exception:
                pass
        if renew_val:
            try:
                tld_obj.renew_price = Decimal(renew_val)
            except Exception:
                pass
        if trans_val:
            try:
                tld_obj.transfer_price = Decimal(trans_val)
            except Exception:
                pass

        tld_obj.is_active = request.POST.get('is_active') in ('on', 'true', '1')

        registrar_id = request.POST.get('registrar_id')
        if registrar_id:
            if registrar_id == 'none':
                tld_obj.registrar = None
            else:
                reg_obj = DomainRegistrar.objects.filter(id=registrar_id).first()
                if reg_obj:
                    tld_obj.registrar = reg_obj

        tld_obj.save()
        cache.clear()
        messages.success(request, f"TLD '{tld_obj.tld}' pricing updated (Provider: {tld_obj.registrar.name if tld_obj.registrar else 'Default'}).")

    # ── 3c. DELETE TLD PRICING ────────────────────────────────────────────────
    elif action_type == 'delete_tld':
        tld_id = request.POST.get('tld_id')
        tld_obj = get_object_or_404(TLDPricing, id=tld_id)
        name = tld_obj.tld
        tld_obj.delete()
        messages.success(request, f"TLD '{name}' deleted from catalogue.")

    # ── 3d. CLEAR / DELETE TLDs BY PROVIDER OR ALL ────────────────────────────
    elif action_type in ('clear_tlds', 'clear_all_tlds', 'delete_tlds_by_provider'):
        registrar_id = request.POST.get('registrar_id', 'all')
        if registrar_id == 'all' or not registrar_id:
            count = TLDPricing.objects.count()
            TLDPricing.objects.all().delete()
            messages.success(request, f"Successfully cleared all {count} TLD extensions from pricing catalogue.")
        else:
            reg_obj = DomainRegistrar.objects.filter(id=registrar_id).first()
            if reg_obj:
                count = TLDPricing.objects.filter(registrar=reg_obj).count()
                TLDPricing.objects.filter(registrar=reg_obj).delete()
                messages.success(request, f"Successfully deleted {count} TLD extensions assigned to '{reg_obj.name}'.")
            else:
                messages.error(request, "Selected registrar provider not found.")

    # ── 3e. SEED / IMPORT TLD CATALOGUE BY PROVIDER ───────────────────────────
    elif action_type in ('seed_bdwebs_tlds', 'seed_tlds', 'import_tlds'):
        registrar_id = request.POST.get('registrar_id')
        preset = request.POST.get('preset', 'all')
        clear_before = request.POST.get('clear_before') in ('on', '1', 'true')

        target_reg = None
        if registrar_id and registrar_id != 'default':
            target_reg = DomainRegistrar.objects.filter(id=registrar_id).first()
        if not target_reg:
            target_reg = DomainRegistrar.objects.filter(is_default=True).first() or DomainRegistrar.objects.filter(is_active=True).first()

        if clear_before:
            if target_reg:
                TLDPricing.objects.filter(registrar=target_reg).delete()
            else:
                TLDPricing.objects.all().delete()

        POPULAR_TLDS = [
            ('.com', '1350.00', '1350.00', '1350.00'),
            ('.net', '1450.00', '1450.00', '1450.00'),
            ('.org', '1500.00', '1500.00', '1500.00'),
            ('.info', '1650.00', '1650.00', '1650.00'),
            ('.biz', '1600.00', '1600.00', '1600.00'),
            ('.co', '2800.00', '2800.00', '2800.00'),
            ('.us', '1350.00', '1350.00', '1350.00'),
            ('.in', '1150.00', '1150.00', '1150.00'),
            ('.co.uk', '1250.00', '1250.00', '1250.00'),
        ]

        BD_CCTLD_TLDS = [
            ('.com.bd', '1800.00', '1800.00', '1800.00'),
            ('.org.bd', '1800.00', '1800.00', '1800.00'),
            ('.net.bd', '1800.00', '1800.00', '1800.00'),
            ('.edu.bd', '1800.00', '1800.00', '1800.00'),
            ('.ac.bd', '1800.00', '1800.00', '1800.00'),
            ('.gov.bd', '1800.00', '1800.00', '1800.00'),
            ('.bangla', '1800.00', '1800.00', '1800.00'),
            ('.bd', '2500.00', '2500.00', '2500.00'),
        ]

        BUDGET_PROMO_TLDS = [
            ('.xyz', '350.00', '1250.00', '1150.00'),
            ('.online', '450.00', '1550.00', '1450.00'),
            ('.site', '450.00', '1550.00', '1450.00'),
            ('.store', '450.00', '1850.00', '1750.00'),
            ('.shop', '550.00', '1950.00', '1850.00'),
            ('.top', '350.00', '850.00', '750.00'),
            ('.club', '650.00', '1500.00', '1400.00'),
        ]

        TECH_STARTUP_TLDS = [
            ('.tech', '650.00', '1950.00', '1850.00'),
            ('.app', '1950.00', '1950.00', '1950.00'),
            ('.dev', '1950.00', '1950.00', '1950.00'),
            ('.ai', '8500.00', '8500.00', '8500.00'),
            ('.io', '4800.00', '4800.00', '4800.00'),
            ('.agency', '1850.00', '2450.00', '2350.00'),
            ('.me', '1750.00', '1750.00', '1750.00'),
            ('.pro', '1650.00', '1650.00', '1650.00'),
        ]

        if preset == 'popular':
            target_list = POPULAR_TLDS
        elif preset == 'bd_cctld':
            target_list = BD_CCTLD_TLDS
        elif preset == 'budget_promo':
            target_list = BUDGET_PROMO_TLDS
        elif preset == 'tech_startup':
            target_list = TECH_STARTUP_TLDS
        else:
            target_list = POPULAR_TLDS + BUDGET_PROMO_TLDS + TECH_STARTUP_TLDS + BD_CCTLD_TLDS

        count = 0
        for ext, reg_p, ren_p, trans_p in target_list:
            TLDPricing.objects.update_or_create(
                tld=ext,
                defaults={
                    'registrar': target_reg,
                    'register_price': Decimal(reg_p),
                    'renew_price': Decimal(ren_p),
                    'transfer_price': Decimal(trans_p),
                    'currency': 'BDT',
                    'is_active': True,
                }
            )
            count += 1

        reg_display_name = target_reg.name if target_reg else "Default Provider"
        messages.success(request, f"Successfully imported {count} TLD extensions assigned to '{reg_display_name}' ({preset.upper()}) into pricing catalogue!")

    # ── 4a. SYNC PACKAGES FROM WHM (TWO-WAY INTEGRATION) ─────────────────────
    elif action_type == 'sync_whm_packages':
        server_id = request.POST.get('server_id')
        if server_id and server_id != 'all':
            servers = Server.objects.filter(id=server_id, is_active=True)
        else:
            servers = Server.objects.filter(is_active=True)

        if not servers.exists():
            messages.error(request, "No active WHM/cPanel servers configured to sync packages from.")
            return redirect_to_admin_tab(action_type, request)

        total_synced = 0
        total_created = 0
        total_updated = 0
        errors = []
        bdt_rate = Decimal(str(getattr(SiteSetting.get_settings(), 'bdt_per_usd', '127.00') or '127.00'))

        for srv in servers:
            try:
                driver = get_driver(srv)
                whm_packages = driver.list_packages()
                for p in whm_packages:
                    pkg_name = str(p.get('name', '')).strip()
                    if not pkg_name:
                        continue

                    is_products_reseller = (srv.driver == ServerDriver.PRODUCTS_RESELLER)
                    panel_pkg_key = (
                        str(p.get('id') or p.get('pid') or p.get('product_id') or pkg_name).strip()
                        if is_products_reseller
                        else pkg_name
                    )

                    # Clean WHM reseller username prefix (e.g. resellerperfect_ or velohoster_)
                    clean_title = re.sub(r'^' + re.escape(srv.api_username) + r'_', '', pkg_name, flags=re.IGNORECASE).strip()
                    base_title = (
                        pkg_name[:100]
                        if is_products_reseller
                        else re.sub(r'\s+', ' ', clean_title.replace('_', ' ').replace('-', ' ')).strip().title()
                    )

                    # Try to find existing HostingPackage without creating duplicates:
                    # 1) Exact panel_package_name match (case-insensitive)
                    existing = HostingPackage.objects.filter(server=srv, panel_package_name__iexact=panel_pkg_key).first()

                    # 2) Match by stripped plan name (handles reseller username prefix changes like resellerperfect_ -> velohoster_)
                    if not existing and not is_products_reseller:
                        for candidate in HostingPackage.objects.filter(server=srv):
                            cand_panel = candidate.panel_package_name or ''
                            cand_stripped = cand_panel.split('_', 1)[1] if '_' in cand_panel else cand_panel
                            if cand_stripped.strip().lower() == clean_title.lower():
                                existing = candidate
                                break

                    # 3) Match by display name (case-insensitive)
                    if not existing:
                        existing = HostingPackage.objects.filter(name__iexact=base_title).first()

                    if existing:
                        existing.panel_package_name = panel_pkg_key
                        existing.disk_quota_mb = p.get('disk_quota_mb', existing.disk_quota_mb)
                        existing.bandwidth_mb = p.get('bandwidth_mb', existing.bandwidth_mb)
                        if is_products_reseller:
                            raw_pr = p.get('pricing')
                            reg_pr = raw_pr.get('productregister', raw_pr) if isinstance(raw_pr, dict) else {}
                            if isinstance(reg_pr, dict):
                                if reg_pr.get('monthly') not in (None, '', '-1', '-1.00'):
                                    existing.monthly_price = (Decimal(str(reg_pr['monthly'])) * bdt_rate).quantize(Decimal('0.01'))
                                if reg_pr.get('quarterly') not in (None, '', '-1', '-1.00'):
                                    existing.quarterly_price = (Decimal(str(reg_pr['quarterly'])) * bdt_rate).quantize(Decimal('0.01'))
                                if reg_pr.get('semiannually') not in (None, '', '-1', '-1.00'):
                                    existing.semi_annual_price = (Decimal(str(reg_pr['semiannually'])) * bdt_rate).quantize(Decimal('0.01'))
                                if reg_pr.get('annually') not in (None, '', '-1', '-1.00'):
                                    existing.annual_price = (Decimal(str(reg_pr['annually'])) * bdt_rate).quantize(Decimal('0.01'))
                                if reg_pr.get('biennially') not in (None, '', '-1', '-1.00'):
                                    existing.biennial_price = (Decimal(str(reg_pr['biennially'])) * bdt_rate).quantize(Decimal('0.01'))
                                if reg_pr.get('triennially') not in (None, '', '-1', '-1.00'):
                                    existing.triennial_price = (Decimal(str(reg_pr['triennially'])) * bdt_rate).quantize(Decimal('0.01'))
                            existing.save(update_fields=[
                                'panel_package_name', 'disk_quota_mb', 'bandwidth_mb',
                                'monthly_price', 'quarterly_price', 'semi_annual_price',
                                'annual_price', 'biennial_price', 'triennial_price', 'updated_at',
                            ])
                        else:
                            existing.is_active = True
                            existing.save(update_fields=['panel_package_name', 'disk_quota_mb', 'bandwidth_mb', 'is_active', 'updated_at'])
                        total_updated += 1
                    else:
                        candidate_name = base_title
                        if HostingPackage.objects.filter(name__iexact=candidate_name).exists():
                            if is_products_reseller:
                                suffix = f" (#{panel_pkg_key})"
                                candidate_name = f"{base_title[:100 - len(suffix)]}{suffix}"
                            else:
                                # Already exists; skip creating duplicate
                                continue

                        # Smart category & target page matching
                        matched_cats = []
                        target_pages = ['home']
                        lower_name = base_title.lower()
                        if 'premium' in lower_name:
                            c = PackageCategory.objects.filter(slug='premium-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['home', 'premium']
                        elif 'domain' in lower_name or 'offer' in lower_name:
                            c = PackageCategory.objects.filter(slug='domain-hosting-offer').first()
                            if c: matched_cats.append(c)
                            target_pages = ['home']
                        elif 'bdix' in lower_name:
                            c = PackageCategory.objects.filter(slug='bdix-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['bdix']
                        elif 'usa' in lower_name:
                            c = PackageCategory.objects.filter(slug='usa-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['usa']
                        elif 'singapore' in lower_name:
                            c = PackageCategory.objects.filter(slug='singapore-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['singapore']
                        elif 'germany' in lower_name:
                            c = PackageCategory.objects.filter(slug='germany-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['germany']
                        elif 'finland' in lower_name:
                            c = PackageCategory.objects.filter(slug='finland-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['finland']
                        elif 'vps' in lower_name:
                            c = PackageCategory.objects.filter(slug='vps-hosting').first()
                            if c: matched_cats.append(c)
                            target_pages = ['vps']

                        raw_pr = p.get('pricing') if is_products_reseller else None
                        reg_pr = raw_pr.get('productregister', raw_pr) if isinstance(raw_pr, dict) else {}
                        m_pr = (Decimal(str(reg_pr['monthly'])) * bdt_rate).quantize(Decimal('0.01')) if is_products_reseller and isinstance(reg_pr, dict) and reg_pr.get('monthly') not in (None, '', '-1', '-1.00') else (Decimal('0.00') if is_products_reseller else Decimal('500.00'))
                        a_pr = (Decimal(str(reg_pr['annually'])) * bdt_rate).quantize(Decimal('0.01')) if is_products_reseller and isinstance(reg_pr, dict) and reg_pr.get('annually') not in (None, '', '-1', '-1.00') else (Decimal('0.00') if is_products_reseller else Decimal('5000.00'))

                        new_pkg = HostingPackage.objects.create(
                            name=candidate_name,
                            server=srv,
                            panel_package_name=panel_pkg_key,
                            monthly_price=m_pr,
                            annual_price=a_pr,
                            disk_quota_mb=p.get('disk_quota_mb', 0 if is_products_reseller else 5120),
                            bandwidth_mb=p.get('bandwidth_mb', 0 if is_products_reseller else 51200),
                            is_featured=False,
                            is_active=not is_products_reseller,
                            target_pages=target_pages,
                        )
                        if matched_cats:
                            new_pkg.category = matched_cats[0]
                            new_pkg.save(update_fields=['category'])
                            new_pkg.categories.set(matched_cats)
                        total_created += 1
                    total_synced += 1
            except Exception as exc:
                logger.exception("Error syncing packages for server %s: %s", srv.name, exc)
                errors.append(f"{srv.name}: {exc!s}")

        # Invalidate packages cache
        cache.clear()

        if total_synced > 0:
            msg = f"WHM Sync Complete: {total_synced} packages processed ({total_created} new imported, {total_updated} updated)!"
            if errors:
                msg += f" Note: {'; '.join(errors)}"
            messages.success(request, msg)
        else:
            if errors:
                messages.error(request, f"WHM package sync failed: {'; '.join(errors)}")
            else:
                messages.info(request, "No packages found on the WHM server to import.")

    elif action_type == 'update_package_markup':
        raw_pct = request.POST.get('package_markup_percent', '0').strip()
        try:
            pct = Decimal(raw_pct or '0.00')
            if pct < Decimal(-100) or pct > Decimal(1000):
                raise ValueError("Markup percentage must be between -100 and 1000.")
            setting = SiteSetting.get_settings()
            if hasattr(setting, 'save'):
                setting.package_markup_percent = pct
                setting.save()
            cache.clear()
            messages.success(request, f"Global package markup updated to {pct:+.2f}% across the website!")
        except Exception as exc:
            messages.error(request, f"Could not update markup percentage: {exc}")

    # ── 4a1. ADD PACKAGE CATEGORY ─────────────────────────────────────────────
    elif action_type == 'add_package_category':
        name = request.POST.get('name', '').strip()
        slug = request.POST.get('slug', '').strip()
        if not slug and name:
            slug = slugify(name)
        description = request.POST.get('description', '').strip()
        sort_order = int(request.POST.get('sort_order', 0) or 0)
        is_active = request.POST.get('is_active', 'on') in ('on', '1', 'true')

        if not name:
            messages.error(request, "Category Name is required.")
            return redirect_to_admin_tab(action_type, request)

        if PackageCategory.objects.filter(slug=slug).exists():
            messages.error(request, f"Category identifier '{slug}' already exists. Choose a distinct name.")
            return redirect_to_admin_tab(action_type, request)

        PackageCategory.objects.create(
            name=name,
            slug=slug,
            description=description,
            sort_order=sort_order,
            is_active=is_active,
        )
        cache.clear()
        messages.success(request, f"Hosting Category '{name}' created successfully!")

    # ── 4a2. EDIT PACKAGE CATEGORY ────────────────────────────────────────────
    elif action_type == 'edit_package_category':
        category_id = request.POST.get('category_id')
        cat = get_object_or_404(PackageCategory, id=category_id)
        cat.name = request.POST.get('name', cat.name).strip()
        new_slug = request.POST.get('slug', '').strip()
        if new_slug:
            cat.slug = slugify(new_slug)
        cat.description = request.POST.get('description', cat.description).strip()
        cat.sort_order = int(request.POST.get('sort_order', cat.sort_order) or 0)
        cat.is_active = request.POST.get('is_active') in ('on', '1', 'true')
        cat.save()
        cache.clear()
        messages.success(request, f"Hosting Category '{cat.name}' updated successfully.")

    # ── 4a3. DELETE PACKAGE CATEGORY ──────────────────────────────────────────
    elif action_type == 'delete_package_category':
        category_id = request.POST.get('category_id')
        cat = get_object_or_404(PackageCategory, id=category_id)
        c_name = cat.name
        HostingPackage.objects.filter(category=cat).update(category=None)
        cat.delete()
        cache.clear()
        messages.success(request, f"Hosting Category '{c_name}' deleted. Associated packages unlinked.")

    # ── 4b. ADD HOSTING PACKAGE (HOSTPRO + OPTIONAL TWO-WAY WHM CREATE) ───────
    # ── 4b. CREATE HOSTING PACKAGE (OPTIONAL WHM SYNC) ────────────────────────
    elif action_type == 'add_package':
        name = request.POST.get('name', '').strip()
        server_id = request.POST.get('server_id')
        panel_package_name = request.POST.get('package_name', '').strip() or request.POST.get('panel_package_name', '').strip() or request.POST.get('whm_package_name', '').strip()
        
        category_ids = request.POST.getlist('category_ids')
        if not category_ids and request.POST.get('category_id'):
            category_ids = [request.POST.get('category_id')]
        category_ids = [cid.strip() for cid in category_ids if cid and cid.strip()]

        target_pages = request.POST.getlist('target_pages')
        if not target_pages and request.POST.get('target_page'):
            target_pages = [request.POST.get('target_page')]
        target_pages = [tp.strip() for tp in target_pages if tp and tp.strip()]
        target_page_legacy = target_pages[0] if (len(target_pages) == 1 and target_pages[0] in dict(HostingPackage.TargetPage.choices)) else (HostingPackage.TargetPage.ALL if len(target_pages) > 1 else HostingPackage.TargetPage.HOME)

        badge_text = request.POST.get('badge_text', '').strip()
        subtitle = request.POST.get('subtitle', '').strip()
        features_list = request.POST.get('features_list', '').strip()
        sort_order = int(request.POST.get('sort_order', 0) or 0)

        # Pricing: At least one of Monthly or Annual must be provided
        monthly_val = request.POST.get('monthly_price', '').strip()
        annual_val = request.POST.get('annual_price', '').strip()

        if not monthly_val and not annual_val:
            messages.error(request, "Please enter at least a Monthly Price or an Annual Price for the package.")
            return redirect_to_admin_tab(action_type, request)

        monthly_price = Decimal(monthly_val) if monthly_val else Decimal('0.00')
        annual_price = Decimal(annual_val) if annual_val else (monthly_price * 10 if monthly_price > 0 else Decimal('0.00'))

        reg_price_val = request.POST.get('regular_price', '').strip()
        regular_price = Decimal(reg_price_val) if reg_price_val else None

        disk_quota_mb = int(request.POST.get('disk_quota_mb', 5120))
        bandwidth_mb = int(request.POST.get('bandwidth_quota_mb', 0) or request.POST.get('bandwidth_mb', 0) or 51200)
        is_featured = request.POST.get('is_featured') in ('on', '1', 'true')
        is_active = request.POST.get('is_active', 'on') in ('on', '1', 'true')
        create_on_whm = request.POST.get('create_on_whm') in ('on', '1', 'true')

        if not name or not server_id or not panel_package_name:
            messages.error(request, "Package Name, WHM Server, and WHM Package Name are required.")
            return redirect_to_admin_tab(action_type, request)

        if HostingPackage.objects.filter(name=name).exists():
            messages.error(request, f"A hosting package named '{name}' already exists. Please use a unique package name.")
            return redirect_to_admin_tab(action_type, request)

        # Sanitize panel_package_name for WHM compatibility
        panel_package_name = panel_package_name.replace('&', 'and')
        panel_package_name = re.sub(r'[^a-zA-Z0-9 ._\-]', '', panel_package_name).strip()
        panel_package_name = re.sub(r'\s+', ' ', panel_package_name)

        server = get_object_or_404(Server, id=server_id)
        cat_obj = PackageCategory.objects.filter(id__in=category_ids).first() if category_ids else None

        # Two-way sync: Create package directly in WHM if requested
        if create_on_whm:
            try:
                driver = get_driver(server)
                whm_res = driver.create_package(panel_package_name, disk_quota_mb=disk_quota_mb, bandwidth_mb=bandwidth_mb)
                if isinstance(whm_res, dict) and whm_res.get('full_package_name'):
                    panel_package_name = whm_res['full_package_name']
                messages.info(request, f"Two-way Sync: Package '{panel_package_name}' was successfully created directly on WHM server '{server.name}'!")
            except Exception as exc:
                messages.error(request, f"WHM package creation failed: {exc!s}. Please resolve WHM issue or uncheck 'Create on WHM'.")
                return redirect_to_admin_tab(action_type, request)

        pkg = HostingPackage.objects.create(
            name=name,
            server=server,
            category=cat_obj,
            target_page=target_page_legacy,
            target_pages=target_pages,
            badge_text=badge_text,
            subtitle=subtitle,
            features_list=features_list,
            sort_order=sort_order,
            panel_package_name=panel_package_name,
            monthly_price=monthly_price,
            annual_price=annual_price,
            regular_price=regular_price,
            disk_quota_mb=disk_quota_mb,
            bandwidth_mb=bandwidth_mb,
            is_featured=is_featured,
            is_active=is_active,
        )
        if category_ids:
            pkg.categories.set(category_ids)

        cache.clear()
        messages.success(request, f"Hosting Package '{name}' saved and linked to WHM plan '{panel_package_name}' on server '{server.name}'!")

    # ── 4c. EDIT HOSTING PACKAGE ──────────────────────────────────────────────
    elif action_type == 'edit_package':
        package_id = request.POST.get('package_id')
        pkg = get_object_or_404(HostingPackage, id=package_id)
        new_name = request.POST.get('name', pkg.name).strip()
        if not new_name:
            messages.error(request, "Package Name cannot be empty.")
            return redirect_to_admin_tab(action_type, request)
        if HostingPackage.objects.filter(name=new_name).exclude(id=pkg.id).exists():
            messages.error(request, f"Another package named '{new_name}' already exists. Please choose a different name.")
            return redirect_to_admin_tab(action_type, request)
        pkg.name = new_name
        
        raw_panel_name = request.POST.get('panel_package_name', pkg.panel_package_name).strip() or request.POST.get('package_name', pkg.panel_package_name).strip()
        raw_panel_name = raw_panel_name.replace('&', 'and')
        raw_panel_name = re.sub(r'[^a-zA-Z0-9 ._\-]', '', raw_panel_name).strip()
        pkg.panel_package_name = re.sub(r'\s+', ' ', raw_panel_name)
        
        # Multi-category update
        if 'category_ids' in request.POST or 'category_id' in request.POST:
            category_ids = request.POST.getlist('category_ids')
            if not category_ids and request.POST.get('category_id'):
                category_ids = [request.POST.get('category_id')]
            category_ids = [cid.strip() for cid in category_ids if cid and cid.strip()]
            pkg.categories.set(category_ids)
            pkg.category = PackageCategory.objects.filter(id__in=category_ids).first() if category_ids else None

        # Multi-page update
        if 'target_pages' in request.POST or 'target_page' in request.POST:
            target_pages = request.POST.getlist('target_pages')
            if not target_pages and request.POST.get('target_page'):
                target_pages = [request.POST.get('target_page')]
            target_pages = [tp.strip() for tp in target_pages if tp and tp.strip()]
            pkg.target_pages = target_pages
            if len(target_pages) == 1 and target_pages[0] in dict(HostingPackage.TargetPage.choices):
                pkg.target_page = target_pages[0]
            elif len(target_pages) > 1:
                pkg.target_page = HostingPackage.TargetPage.ALL

        pkg.badge_text = request.POST.get('badge_text', pkg.badge_text).strip()
        pkg.subtitle = request.POST.get('subtitle', pkg.subtitle).strip()
        pkg.features_list = request.POST.get('features_list', pkg.features_list).strip()
        
        sort_order_val = request.POST.get('sort_order')
        if sort_order_val is not None:
            try:
                pkg.sort_order = int(sort_order_val or 0)
            except (ValueError, TypeError):
                pass

        # Pricing update
        monthly_val = request.POST.get('monthly_price', '').strip()
        annual_val = request.POST.get('annual_price', '').strip()

        if monthly_val:
            try:
                pkg.monthly_price = Decimal(monthly_val)
            except Exception:
                pkg.monthly_price = Decimal('0.00')
        else:
            pkg.monthly_price = Decimal('0.00')

        if annual_val:
            try:
                pkg.annual_price = Decimal(annual_val)
            except Exception:
                pass
        elif pkg.monthly_price and pkg.monthly_price > 0:
            pkg.annual_price = pkg.monthly_price * 10

        reg_val = request.POST.get('regular_price', '').strip()
        if reg_val:
            try:
                pkg.regular_price = Decimal(reg_val)
            except Exception:
                pkg.regular_price = None
        else:
            pkg.regular_price = None

        if 'markup_percent' in request.POST:
            markup_val = request.POST.get('markup_percent', '').strip()
            if markup_val:
                try:
                    pkg.markup_percent = Decimal(markup_val)
                except Exception:
                    pkg.markup_percent = None
            else:
                pkg.markup_percent = None

        disk_val = request.POST.get('disk_quota_mb', '').strip()
        if disk_val:
            try:
                pkg.disk_quota_mb = int(disk_val)
            except Exception:
                pass
        bw_val = request.POST.get('bandwidth_mb', '').strip()
        if bw_val:
            try:
                pkg.bandwidth_mb = int(bw_val)
            except Exception:
                pass

        pkg.is_featured = request.POST.get('is_featured') in ('on', '1', 'true')
        pkg.is_active = request.POST.get('is_active') in ('on', '1', 'true')
        try:
            pkg.save()
        except IntegrityError:
            messages.error(request, f"Could not update package: a package named '{pkg.name}' already exists.")
            return redirect_to_admin_tab(action_type, request)
        cache.clear()
        messages.success(request, f"Hosting Package '{pkg.name}' updated successfully.")

    # ── 4d. DELETE HOSTING PACKAGE (OPTIONAL WHM REMOVAL) ─────────────────────
    elif action_type == 'delete_package':
        package_id = request.POST.get('package_id')
        pkg = get_object_or_404(HostingPackage, id=package_id)
        pkg_name = pkg.name
        delete_from_whm = request.POST.get('delete_from_whm') in ('on', '1', 'true')

        # Safely detach any existing accounts before deletion
        pkg.accounts.all().update(package=None)

        if delete_from_whm:
            try:
                driver = get_driver(pkg.server)
                driver.delete_package(pkg.panel_package_name)
                messages.info(request, f"Removed plan '{pkg.panel_package_name}' from WHM server.")
            except Exception as exc:
                messages.warning(request, f"WHM package removal note: {exc!s}")

        pkg.delete()
        cache.clear()
        messages.success(request, f"Hosting Package '{pkg_name}' deleted successfully.")

    # ── 5a. CREATE / PROVISION MANUAL HOSTING ACCOUNT ─────────────────────────
    elif action_type == 'create_hosting_account':
        user_email = request.POST.get('user_email', '').strip()
        domain_name = request.POST.get('domain', '').strip().lower()
        server_id = request.POST.get('server_id')
        package_id = request.POST.get('package_id')
        custom_username = request.POST.get('username', '').strip().lower()
        custom_password = request.POST.get('password', '').strip()
        auto_provision_now = request.POST.get('auto_provision') in ('on', '1', 'true')

        if not user_email or not domain_name or not server_id or not package_id:
            messages.error(request, "Client Email, Domain Name, Server, and Package are required.")
            return redirect_to_admin_tab(action_type, request)

        # Find or create user
        target_user = User.objects.filter(email__iexact=user_email).first()
        if not target_user:
            target_user = User.objects.create_user(
                email=user_email,
                first_name=user_email.split('@')[0].capitalize(),
                last_name='Client',
                password=custom_password or 'ClientPass123!',
                role=User.Role.CLIENT,
            )
            ClientProfile.objects.create(user=target_user)

        server = get_object_or_404(Server, id=server_id)
        package = get_object_or_404(HostingPackage, id=package_id)

        billing_cycle = request.POST.get('billing_cycle', BillingCycle.MONTHLY)
        custom_next_due_str = request.POST.get('next_due_date', '').strip()
        custom_amount_str = request.POST.get('amount', '').strip()

        # Calculate next_due_date
        days_map = {
            'monthly': 30,
            'quarterly': 90,
            'semi_annual': 180,
            'annual': 365,
            'biennial': 730,
            'triennial': 1095,
        }
        today = timezone.now().date()
        if custom_next_due_str:
            try:
                due_date = datetime.strptime(custom_next_due_str, '%Y-%m-%d').date()
            except ValueError:
                due_date = today + timezone.timedelta(days=days_map.get(billing_cycle, 30))
        else:
            due_date = today + timezone.timedelta(days=days_map.get(billing_cycle, 30))

        # Determine price amount
        if custom_amount_str:
            try:
                price_amount = Decimal(custom_amount_str)
            except Exception:
                price_amount = package.get_cycle_sell_price(billing_cycle)
        else:
            price_amount = package.get_cycle_sell_price(billing_cycle)

        clean_user = custom_username or ProvisioningService.generate_cpanel_username(domain_name)
        plain_pass = custom_password or ProvisioningService.generate_secure_password()

        account = HostingAccount.objects.create(
            user=target_user,
            package=package,
            server=server,
            domain=domain_name,
            username=clean_user,
            status=HostingAccount.Status.ACTIVE if auto_provision_now else HostingAccount.Status.PENDING,
            billing_cycle=billing_cycle,
            amount=price_amount,
            next_due_date=due_date,
        )
        account.set_account_password(plain_pass)
        account.save()

        if auto_provision_now:
            try:
                driver = get_driver(server)
                driver.create_account(
                    domain=domain_name,
                    username=clean_user,
                    password=plain_pass,
                    package_name=package.panel_package_name,
                    email=target_user.email,
                )
                account.provisioned_at = timezone.now()
                account.save(update_fields=['provisioned_at'])
                messages.success(request, f"Hosting account '{domain_name}' created & provisioned on WHM! Expiry: {account.next_due_date} ({account.get_billing_cycle_display()})")
            except Exception as exc:
                account.status = HostingAccount.Status.PENDING
                account.save(update_fields=['status'])
                messages.warning(request, f"Account saved locally, but WHM provisioning returned: {exc!s}")
        else:
            messages.success(request, f"Hosting account for '{domain_name}' created in PENDING status. Expiry: {account.next_due_date}")

    # ── 5b. HOSTING ACCOUNT ACTIONS (SUSPEND / UNSUSPEND / TERMINATE / PROVISION / PASSWORD / EMAIL / EDIT)
    elif action_type in ('account_action', 'hosting_account_action', 'edit_hosting_account'):
        account_id = request.POST.get('account_id')
        sub_action = request.POST.get('sub_action') or request.POST.get('action') or ('edit' if action_type == 'edit_hosting_account' else None)
        account = get_object_or_404(HostingAccount, id=account_id)

        if sub_action == 'edit':
            package_id = request.POST.get('package_id')
            billing_cycle = request.POST.get('billing_cycle')
            next_due_str = request.POST.get('next_due_date', '').strip()
            status_val = request.POST.get('status')
            amount_str = request.POST.get('amount', '').strip()

            if package_id:
                new_pkg = HostingPackage.objects.filter(id=package_id).first()
                if new_pkg and new_pkg != account.package:
                    try:
                        driver = get_driver(account.server)
                        driver.change_package(account.username, new_pkg.panel_package_name)
                    except Exception as exc:
                        logger.warning("WHM changepackage: %s", exc)
                    account.package = new_pkg

            if billing_cycle in dict(BillingCycle.choices):
                account.billing_cycle = billing_cycle

            if next_due_str:
                try:
                    account.next_due_date = datetime.strptime(next_due_str, '%Y-%m-%d').date()
                except ValueError:
                    pass

            if status_val in dict(HostingAccount.Status.choices):
                account.status = status_val

            if amount_str:
                try:
                    account.amount = Decimal(amount_str)
                except Exception:
                    pass

            account.save()
            messages.success(request, f"Hosting account '{account.domain}' updated! Expiry: {account.next_due_date} ({account.get_billing_cycle_display()})")

        if sub_action == 'provision':
            account.status = HostingAccount.Status.ACTIVE
            account.provisioned_at = timezone.now()
            if not account.next_due_date:
                account.next_due_date = timezone.now().date() + timezone.timedelta(days=30)
            account.save(update_fields=['status', 'provisioned_at', 'next_due_date'])
            try:
                driver = get_driver(account.server)
                plain_pass = secrets.token_urlsafe(14)
                driver.create_account(
                    domain=account.domain,
                    username=account.username,
                    password=plain_pass,
                    package_name=account.package.panel_package_name,
                    email=account.user.email,
                )
                messages.success(request, f"Account '{account.domain}' provisioned successfully on WHM server '{account.server.name}'! (Password: {plain_pass})")
            except Exception as exc:
                messages.warning(request, f"Provisioning dispatched locally, WHM response: {exc!s}")

        elif sub_action == 'change_password':
            new_password = request.POST.get('new_password', '').strip() or request.POST.get('password', '').strip()
            if not new_password:
                messages.error(request, "New password cannot be empty.")
                return redirect_to_admin_tab(action_type, request)
            try:
                driver = get_driver(account.server)
                driver.change_password(account.username, new_password)
                messages.success(request, f"Password for cPanel account '{account.username}' ({account.domain}) updated on WHM!")
            except Exception as exc:
                messages.error(request, f"Failed to change password on WHM: {exc!s}")

        elif sub_action == 'change_email':
            new_email = request.POST.get('new_email', '').strip().lower() or request.POST.get('email', '').strip().lower()
            if not new_email:
                messages.error(request, "New contact email cannot be empty.")
                return redirect_to_admin_tab(action_type, request)
            try:
                driver = get_driver(account.server)
                driver.change_email(account.username, new_email)
                # Also update user email if requested
                if request.POST.get('update_user_email') in ('on', '1', 'true'):
                    account.user.email = new_email
                    account.user.save(update_fields=['email'])
                messages.success(request, f"Contact email for '{account.username}' ({account.domain}) updated to '{new_email}' on WHM!")
            except Exception as exc:
                messages.error(request, f"Failed to change email on WHM: {exc!s}")

        elif sub_action == 'suspend':
            reason = request.POST.get('reason', '').strip() or 'Suspended by Administrator for Non-Payment'
            try:
                driver = get_driver(account.server)
                driver.suspend_account(account.username, reason=reason)
                account.status = HostingAccount.Status.SUSPENDED
                account.save(update_fields=['status'])
                messages.warning(request, f"Hosting account '{account.domain}' has been SUSPENDED on WHM. Reason: {reason}")
            except Exception as exc:
                account.status = HostingAccount.Status.SUSPENDED
                account.save(update_fields=['status'])
                messages.warning(request, f"Account '{account.domain}' marked SUSPENDED locally: {exc}")

        elif sub_action == 'unsuspend':
            try:
                driver = get_driver(account.server)
                driver.unsuspend_account(account.username)
                account.status = HostingAccount.Status.ACTIVE
                account.save(update_fields=['status'])
                messages.success(request, f"Hosting account '{account.domain}' has been UNSUSPENDED on WHM.")
            except Exception as exc:
                account.status = HostingAccount.Status.ACTIVE
                account.save(update_fields=['status'])
                messages.warning(request, f"Account '{account.domain}' marked ACTIVE locally: {exc}")

        elif sub_action == 'terminate':
            try:
                driver = get_driver(account.server)
                driver.terminate_account(account.username)
                messages.warning(request, f"Hosting account '{account.domain}' ({account.username}) terminated from WHM server '{account.server.name}'.")
            except Exception as exc:
                logger.warning("WHM terminate call: %s", exc)
                messages.warning(request, f"WHM termination notice: {exc!s}")
            account.status = HostingAccount.Status.TERMINATED
            account.save(update_fields=['status'])
            messages.error(request, f"Hosting account '{account.domain}' status updated to TERMINATED.")

        elif sub_action == 'delete' or action_type == 'delete_hosting_account':
            delete_from_server = request.POST.get('delete_from_server') in ('on', '1', 'true')
            if delete_from_server:
                try:
                    driver = get_driver(account.server)
                    driver.terminate_account(account.username)
                    messages.info(request, f"Removed '{account.username}' from WHM server.")
                except Exception as exc:
                    messages.warning(request, f"WHM removal notice: {exc!s}")
            dom_title = account.domain
            Invoice.objects.filter(hosting_account=account).update(hosting_account=None)
            account.delete()
            messages.success(request, f"Hosting account '{dom_title}' deleted permanently from database.")

    # ── 5c. SYNC ACCOUNTS FROM WHM (TWO-WAY INTEGRATION) ─────────────────────

    elif action_type == 'sync_whm_accounts':
        server_id = request.POST.get('server_id')
        if server_id and server_id != 'all':
            servers = Server.objects.filter(id=server_id, is_active=True)
        else:
            servers = Server.objects.filter(is_active=True)

        if not servers.exists():
            messages.error(request, "No active WHM/cPanel servers configured to sync accounts from.")
            return redirect_to_admin_tab(action_type, request)

        total_synced = 0
        total_created = 0
        total_updated = 0
        errors = []
        bdt_rate = Decimal(str(getattr(SiteSetting.get_settings(), 'bdt_per_usd', '127.00') or '127.00'))

        for srv in servers:
            try:
                driver = get_driver(srv)
                whm_accounts = driver.list_accounts()
                for a in whm_accounts:
                    uname = a.get('username', '').strip()
                    dom = a.get('domain', '').strip().lower()
                    email = a.get('email', '').strip().lower()
                    plan = a.get('plan', '').strip()
                    is_suspended = a.get('is_suspended', False)

                    if not uname or not dom:
                        continue

                    # Find or create client user
                    clean_email = email if (email and email not in ('*unknown*', 'unknown', 'none', '')) else f"contact@{dom}"
                    client_user = User.objects.filter(email__iexact=clean_email).first()
                    if not client_user:
                        client_user = User.objects.create_user(
                            email=clean_email,
                            first_name=uname.capitalize(),
                            last_name='Client',
                            password='ClientPass123!',
                            role=User.Role.CLIENT,
                        )
                        ClientProfile.objects.create(user=client_user, company_name=dom)

                    # Find or link package
                    pkg = HostingPackage.objects.filter(server=srv, panel_package_name=plan).first()
                    if not pkg:
                        pkg = HostingPackage.objects.filter(server=srv).first()
                    if not pkg:
                        pkg = HostingPackage.objects.create(
                            name=f"{plan.title() or 'Default'} ({srv.name})",
                            server=srv,
                            panel_package_name=plan or 'default',
                            monthly_price=Decimal('500.00'),
                            annual_price=Decimal('5000.00'),
                            disk_quota_mb=5120,
                            bandwidth_mb=51200,
                            is_active=True,
                        )

                    today = timezone.now().date()
                    acct = HostingAccount.objects.filter(server=srv, username=uname).first()
                    if not acct:
                        acct = HostingAccount.objects.filter(domain=dom).first()

                    if acct:
                        acct.server = srv
                        acct.username = uname
                        acct.domain = dom
                        if not acct.user or acct.user.is_staff or acct.user.email in ('*unknown*', 'unknown'):
                            acct.user = client_user
                        if pkg:
                            acct.package = pkg
                        acct.status = HostingAccount.Status.SUSPENDED if is_suspended else HostingAccount.Status.ACTIVE
                        if not acct.next_due_date:
                            acct.next_due_date = today + timezone.timedelta(days=30)
                        acct.save()
                        total_updated += 1
                    else:
                        HostingAccount.objects.create(
                            user=client_user,
                            package=pkg,
                            server=srv,
                            domain=dom,
                            username=uname,
                            billing_cycle=BillingCycle.MONTHLY,
                            amount=pkg.monthly_price if pkg else Decimal('500.00'),
                            status=HostingAccount.Status.SUSPENDED if is_suspended else HostingAccount.Status.ACTIVE,
                            provisioned_at=timezone.now(),
                            next_due_date=today + timezone.timedelta(days=30),
                        )
                        total_created += 1
                    total_synced += 1

            except Exception as exc:
                logger.exception("Error syncing WHM accounts for server %s: %s", srv.name, exc)
                errors.append(f"{srv.name}: {exc!s}")

        if total_synced > 0:
            msg = f"WHM Accounts Sync Complete: {total_synced} accounts processed ({total_created} newly imported, {total_updated} synchronized)!"
            if errors:
                msg += f" Note: {'; '.join(errors)}"
            messages.success(request, msg)
        else:
            if errors:
                messages.error(request, f"WHM account sync failed: {'; '.join(errors)}")
            else:
                messages.info(request, "No accounts found on the WHM server to import.")

    # ── 6a. REGISTER / ADD DOMAIN RECORD ──────────────────────────────────────
    elif action_type == 'add_domain_order':
        user_email = request.POST.get('user_email', '').strip()
        domain_name = request.POST.get('domain_name', '').strip().lower()
        registrar_id = request.POST.get('registrar_id')
        years = int(request.POST.get('registration_years', 1))
        auto_provision = request.POST.get('auto_provision') in ('on', '1', 'true')

        target_user = User.objects.filter(email__iexact=user_email).first()
        if not target_user:
            target_user = User.objects.create_user(
                email=user_email,
                first_name=user_email.split('@')[0].capitalize(),
                last_name='Client',
                password='ClientPass123!',
                role=User.Role.CLIENT,
            )
            ClientProfile.objects.create(user=target_user)

        registrar = DomainRegistrar.objects.filter(id=registrar_id).first() if registrar_id else DomainRegistrar.objects.filter(is_default=True).first()

        dom = Domain.objects.create(
            user=target_user,
            registrar=registrar,
            domain_name=domain_name,
            registration_years=years,
            status=Domain.Status.ACTIVE if auto_provision else Domain.Status.PENDING,
            registration_date=timezone.now().date(),
            expiry_date=timezone.now().date() + timezone.timedelta(days=365 * years),
            next_due_date=timezone.now().date() + timezone.timedelta(days=365 * years),
        )

        if auto_provision and registrar:
            try:
                DomainService.provision_domain(str(dom.id))
                messages.success(request, f"Domain '{domain_name}' registered via {registrar.name} API!")
            except Exception as exc:
                messages.warning(request, f"Domain created locally, but registrar returned: {exc!s}")
        else:
            messages.success(request, f"Domain record for '{domain_name}' saved.")

    # ── 6b. DOMAIN ACTION (REGISTER AT REGISTRAR NOW) ─────────────────────────
    elif action_type == 'domain_action':
        domain_id = request.POST.get('domain_id')
        domain = get_object_or_404(Domain, id=domain_id)
        try:
            DomainService.provision_domain(str(domain.id))
            messages.success(request, f"Domain '{domain.domain_name}' registered successfully via Registrar API!")
        except Exception as exc:
            messages.error(request, f"Failed to register '{domain.domain_name}': {exc!s}")

    # ── 6c. EDIT DOMAIN / EXTEND OR REDUCE VALIDITY (MEYAD) ───────────────────
    elif action_type == 'edit_domain':
        domain_id = request.POST.get('domain_id')
        dom = get_object_or_404(Domain, id=domain_id)

        reg_years_str = request.POST.get('registration_years', '').strip()
        reg_date_str = request.POST.get('registration_date', '').strip()
        exp_date_str = request.POST.get('expiry_date', '').strip()
        next_due_str = request.POST.get('next_due_date', '').strip()
        status_val = request.POST.get('status', '').strip()
        auto_renew = request.POST.get('auto_renew') in ('on', '1', 'true')
        registrar_id = request.POST.get('registrar_id')
        ns1 = request.POST.get('nameserver_1', '').strip()
        ns2 = request.POST.get('nameserver_2', '').strip()

        if reg_years_str:
            try:
                dom.registration_years = max(1, int(reg_years_str))
            except ValueError:
                pass

        if reg_date_str:
            try:
                dom.registration_date = datetime.strptime(reg_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        if exp_date_str:
            try:
                dom.expiry_date = datetime.strptime(exp_date_str, '%Y-%m-%d').date()
                if not next_due_str:
                    dom.next_due_date = dom.expiry_date
            except ValueError:
                pass

        if next_due_str:
            try:
                dom.next_due_date = datetime.strptime(next_due_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        if status_val in dict(Domain.Status.choices):
            dom.status = status_val

        dom.auto_renew = auto_renew

        if registrar_id:
            reg_obj = DomainRegistrar.objects.filter(id=registrar_id).first()
            if reg_obj:
                dom.registrar = reg_obj

        if ns1:
            dom.nameserver_1 = ns1
        if ns2:
            dom.nameserver_2 = ns2

        dom.save()
        messages.success(request, f"Domain '{dom.domain_name}' updated! New Expiry Date (মেয়াদ): {dom.expiry_date} ({dom.registration_years} Yr(s)).")

    # ── 6d. DELETE DOMAIN RECORD ──────────────────────────────────────────────
    elif action_type == 'delete_domain':
        domain_id = request.POST.get('domain_id')
        domain = get_object_or_404(Domain, id=domain_id)
        d_name = domain.domain_name
        Invoice.objects.filter(domain=domain).update(domain=None)
        domain.delete()
        messages.success(request, f"Domain record for '{d_name}' deleted permanently.")


    # ── 6c. SYNC DOMAINS FROM REGISTRAR (TWO-WAY INTEGRATION) ─────────────────
    elif action_type == 'sync_registrar_domains':
        registrar_id = request.POST.get('registrar_id')
        if registrar_id and registrar_id != 'all':
            registrars = DomainRegistrar.objects.filter(id=registrar_id, is_active=True)
        else:
            registrars = DomainRegistrar.objects.filter(is_active=True)

        if not registrars.exists():
            messages.error(request, "No active domain registrars configured to sync domains from.")
            return redirect_to_admin_tab(action_type, request)

        total_synced = 0
        total_created = 0
        total_updated = 0
        errors = []

        default_client = User.objects.filter(role=User.Role.CLIENT).first() or request.user

        for reg in registrars:
            try:
                driver = get_registrar_driver(reg)
                if hasattr(driver, 'list_domains'):
                    domains_list = driver.list_domains()
                    for d in domains_list:
                        dname = (d.get('domain') or d.get('domainname') or d.get('name') or '').strip().lower()
                        if not dname:
                            continue

                        exp_str = d.get('expiry_date') or d.get('expirydate') or d.get('expires_at') or d.get('nextduedate')
                        status_str = (d.get('status') or 'active').lower()

                        exp_date = None
                        if exp_str:
                            for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S', '%d-%m-%Y'):
                                try:
                                    exp_date = datetime.strptime(str(exp_str).strip()[:10], fmt).date()
                                    break
                                except Exception:
                                    pass

                        dom_obj = Domain.objects.filter(domain_name=dname).first()
                        if dom_obj:
                            dom_obj.registrar = reg
                            if exp_date:
                                dom_obj.expiry_date = exp_date
                                dom_obj.next_due_date = exp_date
                            dom_obj.status = Domain.Status.ACTIVE if status_str == 'active' else Domain.Status.SUSPENDED
                            dom_obj.save()
                            total_updated += 1
                        else:
                            Domain.objects.create(
                                user=default_client,
                                registrar=reg,
                                domain_name=dname,
                                registration_years=1,
                                status=Domain.Status.ACTIVE if status_str == 'active' else Domain.Status.PENDING,
                                registration_date=timezone.now().date(),
                                expiry_date=exp_date or (timezone.now().date() + timezone.timedelta(days=365)),
                                next_due_date=exp_date or (timezone.now().date() + timezone.timedelta(days=365)),
                                auto_renew=True,
                            )
                            total_created += 1
                        total_synced += 1
                else:
                    errors.append(f"{reg.name}: list_domains not supported by driver")
            except Exception as exc:
                logger.exception("Error syncing domains from %s: %s", reg.name, exc)
                errors.append(f"{reg.name}: {exc!s}")

        if total_synced > 0:
            msg = f"Domain Sync Complete: {total_synced} domains processed ({total_created} newly imported, {total_updated} synchronized)!"
            if errors:
                msg += f" Note: {'; '.join(errors)}"
            messages.success(request, msg)
        else:
            if errors:
                messages.error(request, f"Domain sync failed: {'; '.join(errors)}")
            else:
                messages.info(request, "No registered domains returned from the Registrar API.")

    # ── 7a. CREATE MANUAL INVOICE ─────────────────────────────────────────────
    elif action_type == 'create_invoice':
        user_email = request.POST.get('user_email', '').strip()
        description = request.POST.get('description', 'Hosting & Cloud Services').strip()
        amount = Decimal(request.POST.get('amount', '0.00'))
        invoice_type = request.POST.get('invoice_type', Invoice.InvoiceType.HOSTING)
        mark_as_paid = request.POST.get('mark_as_paid') in ('on', '1', 'true')

        target_user = User.objects.filter(email__iexact=user_email).first()
        if not target_user:
            messages.error(request, f"Client with email '{user_email}' not found.")
            return redirect_to_admin_tab(action_type, request)

        today = timezone.now().date()
        inv_number = f"INV-{uuid.uuid4().hex[:6].upper()}"
        inv = Invoice.objects.create(
            invoice_number=inv_number,
            user=target_user,
            invoice_type=invoice_type,
            status=Invoice.Status.PAID if mark_as_paid else Invoice.Status.UNPAID,
            subtotal=amount,
            total=amount,
            issued_date=today,
            due_date=today + timezone.timedelta(days=7),
            paid_at=timezone.now() if mark_as_paid else None,
        )
        InvoiceItem.objects.create(
            invoice=inv,
            description=description,
            quantity=Decimal('1.00'),
            unit_price=amount,
            line_total=amount,
        )
        if mark_as_paid:
            Transaction.objects.create(
                invoice=inv,
                user=target_user,
                gateway=Gateway.MANUAL,
                status=Transaction.Status.SUCCESS,
                gateway_transaction_id=f"MANUAL-{uuid.uuid4().hex[:8].upper()}",
                amount=amount,
                gateway_response={'operator': request.user.email, 'type': 'manual_admin_creation'}
            )
        messages.success(request, f"Invoice #{inv_number} created for '{target_user.email}' (৳{amount}).")

    # ── 7b. INVOICE / ORDER ACTION (APPROVE & AUTOMATICALLY PROVISION DOMAIN & HOSTING)
    elif action_type in ('approve_order', 'mark_invoice_paid', 'invoice_action'):
        invoice_id = request.POST.get('invoice_id')
        invoice = get_object_or_404(Invoice, id=invoice_id)

        if invoice.status != Invoice.Status.PAID:
            # Settle any pending manual payment transaction submitted by the client
            pending_txns = Transaction.objects.filter(invoice=invoice, status=Transaction.Status.PENDING)
            if pending_txns.exists():
                for p_txn in pending_txns:
                    p_txn.status = Transaction.Status.SUCCESS
                    resp = p_txn.gateway_response or {}
                    resp['approved_by'] = request.user.email
                    resp['approved_at'] = timezone.now().isoformat()
                    p_txn.gateway_response = resp
                    p_txn.save(update_fields=['status', 'gateway_response', 'updated_at'])
            else:
                Transaction.objects.create(
                    invoice=invoice,
                    user=invoice.user,
                    gateway=Gateway.MANUAL,
                    status=Transaction.Status.SUCCESS,
                    gateway_transaction_id=f"ADMIN-APPROVE-{uuid.uuid4().hex[:8].upper()}",
                    amount=invoice.total,
                    gateway_response={'channel': 'admin_custom_dashboard', 'operator': request.user.email, 'type': 'admin_order_approval'},
                )
            invoice.mark_paid()
            invoice.save(update_fields=['status', 'paid_at', 'updated_at'])

            provision_reports = []

            # 1. Automatic Hosting Account Provisioning on WHM / cPanel
            if invoice.hosting_account:
                acct = invoice.hosting_account
                cycle_days = {
                    'monthly': 30,
                    'quarterly': 90,
                    'semi_annual': 180,
                    'annual': 365,
                    'biennial': 730,
                    'triennial': 1095,
                }
                days = cycle_days.get(acct.billing_cycle, 30)
                try:
                    driver = get_driver(acct.server)
                    plain_pass = acct.get_account_password() or ProvisioningService.generate_secure_password()
                    driver.create_account(
                        domain=acct.domain,
                        username=acct.username,
                        password=plain_pass,
                        package_name=acct.package.panel_package_name,
                        email=acct.user.email,
                    )
                    acct.status = HostingAccount.Status.ACTIVE
                    acct.provisioned_at = timezone.now()
                    if not acct.next_due_date:
                        acct.next_due_date = timezone.now().date() + timezone.timedelta(days=days)
                    acct.save(update_fields=['status', 'provisioned_at', 'next_due_date'])
                    provision_reports.append(f"✓ Hosting '{acct.domain}' created on cPanel ({acct.server.name})")
                except Exception as exc:
                    logger.warning("Synchronous cPanel provisioning note for %s: %s", acct.domain, exc)
                    # Mark active and fallback to Celery async queue
                    acct.status = HostingAccount.Status.ACTIVE
                    acct.provisioned_at = timezone.now()
                    if not acct.next_due_date:
                        acct.next_due_date = timezone.now().date() + timezone.timedelta(days=days)
                    acct.save(update_fields=['status', 'provisioned_at', 'next_due_date'])
                    try:
                        provision_hosting_account.delay(str(acct.id))
                    except Exception:
                        pass
                    provision_reports.append(f"✓ Hosting '{acct.domain}' activated ({exc!s})")

            # 2. Automatic Domain Registration via Wholesale Registrar API
            if invoice.domain:
                dom = invoice.domain
                years = dom.registration_years or 1
                try:
                    DomainService.provision_domain(str(dom.id))
                    provision_reports.append(f"✓ Domain '{dom.domain_name}' registered via Wholesale Registrar API")
                except Exception as exc:
                    logger.error("Admin invoice domain auto-provision failed: %s", exc)
                    dom.status = Domain.Status.ACTIVE
                    dom.registration_date = timezone.now().date()
                    dom.expiry_date = timezone.now().date() + timezone.timedelta(days=365 * years)
                    dom.next_due_date = dom.expiry_date
                    dom.save(update_fields=['status', 'registration_date', 'expiry_date', 'next_due_date'])
                    provision_reports.append(f"✓ Domain '{dom.domain_name}' activated ({exc!s})")

            summary_text = " | ".join(provision_reports) if provision_reports else "Payment confirmed & activated"
            messages.success(request, f"Order #{invoice.invoice_number} APPROVED! {summary_text}")
        else:
            messages.info(request, f"Invoice #{invoice.invoice_number} was already settled.")


    # ── 7c. DELETE INVOICE / ORDER ───────────────────────────────────────────
    elif action_type == 'delete_invoice':
        invoice_id = request.POST.get('invoice_id')
        invoice = get_object_or_404(Invoice, id=invoice_id)
        inv_num = invoice.invoice_number
        invoice.items.all().delete()
        invoice.transactions.all().delete()
        invoice.delete()
        messages.success(request, f"Invoice #{inv_num} and associated records deleted permanently.")

    # ── 7d. CANCEL INVOICE ───────────────────────────────────────────────────
    elif action_type == 'cancel_invoice':
        invoice_id = request.POST.get('invoice_id')
        invoice = get_object_or_404(Invoice, id=invoice_id)
        invoice.status = Invoice.Status.CANCELLED
        invoice.save(update_fields=['status'])
        messages.warning(request, f"Invoice #{invoice.invoice_number} marked as CANCELLED.")

    # ── 8a. ADD NEW CLIENT ───────────────────────────────────────────────────
    elif action_type == 'add_client':
        email = request.POST.get('email', '').strip().lower()
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        phone = request.POST.get('phone', '').strip()
        company = request.POST.get('company_name', '').strip()
        password = request.POST.get('password', '').strip() or 'ClientPass123!'
        credit = Decimal(request.POST.get('credit_balance', '0.00'))

        if not email or not first_name:
            messages.error(request, "Email and First Name are required.")
            return redirect_to_admin_tab(action_type, request)

        if User.objects.filter(email__iexact=email).exists():
            messages.error(request, f"User with email '{email}' already exists.")
            return redirect_to_admin_tab(action_type, request)

        new_user = User.objects.create_user(
            email=email,
            first_name=first_name,
            last_name=last_name or 'Client',
            password=password,
            role=User.Role.CLIENT,
        )
        ClientProfile.objects.create(
            user=new_user,
            phone=phone,
            company_name=company,
            credit_balance=credit,
        )
        messages.success(request, f"Client '{new_user.get_full_name()}' ({email}) registered successfully!")

    # ── 8b. CLIENT WALLET CREDIT ADJUSTMENT ───────────────────────────────────
    elif action_type in ('adjust_wallet', 'adjust_credit'):
        user_id = request.POST.get('client_id') or request.POST.get('user_id')
        amount = Decimal(request.POST.get('amount', '0.00'))
        target_user = get_object_or_404(User, id=user_id)
        profile, _ = ClientProfile.objects.get_or_create(user=target_user)

        profile.credit_balance += amount
        profile.credit_balance = max(profile.credit_balance, Decimal('0.00'))
        profile.save(update_fields=['credit_balance'])

        messages.success(
            request,
            f"Wallet credit for '{target_user.email}' updated by ৳{amount}. New Balance: ৳{profile.credit_balance}"
        )

    # ── 8c. EDIT CLIENT & RESET PASSWORD ─────────────────────────────────────
    elif action_type == 'edit_client':
        client_id = request.POST.get('client_id')
        target_user = get_object_or_404(User, id=client_id)

        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        phone = request.POST.get('phone', '').strip()
        company = request.POST.get('company_name', '').strip()
        role = request.POST.get('role', target_user.role)
        is_active = request.POST.get('is_active') in ('on', '1', 'true')
        new_password = request.POST.get('new_password', '').strip()

        if email and email != target_user.email:
            if User.objects.filter(email__iexact=email).exclude(id=target_user.id).exists():
                messages.error(request, f"Email address '{email}' is already taken by another user.")
                return redirect_to_admin_tab(action_type, request)
            target_user.email = email

        if first_name:
            target_user.first_name = first_name
        if last_name:
            target_user.last_name = last_name

        if role in dict(User.Role.choices):
            target_user.role = role
        target_user.is_active = is_active

        if new_password:
            target_user.set_password(new_password)

        target_user.save()

        profile, _ = ClientProfile.objects.get_or_create(user=target_user)
        profile.phone = phone
        profile.company_name = company
        profile.save()

        pass_note = " (Password reset successfully)" if new_password else ""
        messages.success(request, f"Client profile for '{target_user.email}' updated successfully!{pass_note}")

    # ── 8d. DELETE CLIENT ────────────────────────────────────────────────────
    elif action_type == 'delete_client':
        client_id = request.POST.get('client_id')
        target_user = get_object_or_404(User, id=client_id)
        if target_user == request.user or target_user.is_superuser:
            messages.error(request, "Cannot delete superadmin or your own account.")
            return redirect_to_admin_tab(action_type, request)

        email = target_user.email
        # Delete related transactions & invoices to prevent ProtectedError
        inv_ids = list(target_user.invoices.values_list('id', flat=True))
        Transaction.objects.filter(invoice_id__in=inv_ids).delete()
        Transaction.objects.filter(user=target_user).delete()
        InvoiceItem.objects.filter(invoice_id__in=inv_ids).delete()
        target_user.invoices.all().delete()
        target_user.hosting_accounts.all().delete()
        target_user.domains.all().delete()

        if hasattr(target_user, 'profile'):
            target_user.profile.delete()
        target_user.delete()
        messages.success(request, f"Client '{email}' and all associated records deleted permanently.")

    # ── 9. UPDATE SITE & SEO SETTINGS (BRANDING, LOGO, WHATSAPP, OG THUMBNAIL, SOCIAL) ───
    elif action_type in ('update_site_settings', 'save_site_settings', 'save_settings'):
        site = SiteSetting.get_settings()
        site.site_title = request.POST.get('site_title', site.site_title).strip()
        site.company_name = request.POST.get('company_name', site.company_name).strip()
        site.tagline = request.POST.get('tagline', site.tagline).strip()
        site.meta_description = request.POST.get('meta_description', site.meta_description).strip()
        site.meta_keywords = request.POST.get('meta_keywords', site.meta_keywords).strip()
        site.show_hero_section = bool(request.POST.get('show_hero_section'))

        site.whatsapp_number = request.POST.get('whatsapp_number', site.whatsapp_number).strip()
        site.support_email = request.POST.get('support_email', site.support_email).strip()
        site.support_phone = request.POST.get('support_phone', site.support_phone).strip()
        site.office_address = request.POST.get('office_address', site.office_address).strip()

        site.facebook_url = request.POST.get('facebook_url', site.facebook_url).strip()
        site.youtube_url = request.POST.get('youtube_url', site.youtube_url).strip()
        site.linkedin_url = request.POST.get('linkedin_url', site.linkedin_url).strip()
        site.instagram_url = request.POST.get('instagram_url', site.instagram_url).strip()
        site.twitter_url = request.POST.get('twitter_url', site.twitter_url).strip()
        site.telegram_url = request.POST.get('telegram_url', site.telegram_url).strip()

        # Direct Image URL inputs (allow updating text URLs)
        logo_url_input = request.POST.get('logo_url', '').strip()
        favicon_url_input = request.POST.get('favicon_url', '').strip()
        thumbnail_url_input = request.POST.get('thumbnail_url', '').strip()
        if logo_url_input != '':
            site.logo_url = logo_url_input
        if favicon_url_input != '':
            site.favicon_url = favicon_url_input
        if thumbnail_url_input != '':
            site.thumbnail_url = thumbnail_url_input

        # Handle Direct Image File Uploads with Cache-Busting Filenames

        from django.conf import settings as dj_settings
        static_img_dir = os.path.join(dj_settings.BASE_DIR, 'static', 'img')
        staticfiles_img_dir = os.path.join(dj_settings.BASE_DIR, 'staticfiles', 'img')
        mediafiles_img_dir = os.path.join(dj_settings.BASE_DIR, 'mediafiles')
        for d in (static_img_dir, staticfiles_img_dir, mediafiles_img_dir):
            os.makedirs(d, exist_ok=True)

        ts = int(time.time())
        if request.FILES.get('logo_file'):
            f = request.FILES['logo_file']
            ext = os.path.splitext(f.name)[1].lower() or '.png'
            filename = f"logo_{ts}{ext}"
            for d in (static_img_dir, staticfiles_img_dir):
                file_path = os.path.join(d, filename)
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            # Also overwrite default logo.png
            for d in (static_img_dir, staticfiles_img_dir):
                f.seek(0)
                file_path = os.path.join(d, f"logo{ext}")
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            site.logo_url = f"/static/img/{filename}"

        if request.FILES.get('favicon_file'):
            f = request.FILES['favicon_file']
            ext = os.path.splitext(f.name)[1].lower() or '.png'
            filename = f"favicon_{ts}{ext}"
            for d in (static_img_dir, staticfiles_img_dir):
                file_path = os.path.join(d, filename)
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            # Also overwrite default favicon.png / favicon.ico
            for d in (static_img_dir, staticfiles_img_dir):
                f.seek(0)
                file_path = os.path.join(d, f"favicon{ext}")
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            site.favicon_url = f"/static/img/{filename}"

        if request.FILES.get('thumbnail_file'):
            f = request.FILES['thumbnail_file']
            ext = os.path.splitext(f.name)[1].lower() or '.png'
            filename = f"og_thumbnail_{ts}{ext}"
            for d in (static_img_dir, staticfiles_img_dir):
                file_path = os.path.join(d, filename)
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            # Also overwrite default og_thumbnail.png
            for d in (static_img_dir, staticfiles_img_dir):
                f.seek(0)
                file_path = os.path.join(d, f"og_thumbnail{ext}")
                with open(file_path, 'wb+') as dest:
                    dest.writelines(f.chunks())
            site.thumbnail_url = f"/static/img/{filename}"

        # WebKoders Payment Gateway
        site.webkoders_base_url = request.POST.get('webkoders_base_url', site.webkoders_base_url).strip() or 'https://payment.webkoders.com'
        site.webkoders_api_key = request.POST.get('webkoders_api_key', site.webkoders_api_key).strip()
        site.webkoders_api_secret = request.POST.get('webkoders_api_secret', site.webkoders_api_secret).strip()
        site.webkoders_webhook_url = request.POST.get('webkoders_webhook_url', getattr(site, 'webkoders_webhook_url', '')).strip() or 'https://velohoster.com/payments/webhook/'

        # Direct Crypto & Binance Pay Settings
        site.usdt_trc20_wallet = request.POST.get('usdt_trc20_wallet', site.usdt_trc20_wallet).strip()
        site.usdt_bep20_wallet = request.POST.get('usdt_bep20_wallet', site.usdt_bep20_wallet).strip()
        site.binance_pay_id = request.POST.get('binance_pay_id', site.binance_pay_id).strip()

        # Gateway Enable/Disable Toggles + Bangla QR Settings
        if 'enable_webkoders_pay' in request.POST:
            site.enable_webkoders_pay = request.POST.get('enable_webkoders_pay') in ('true', '1', 'on')
        elif 'webkoders_base_url' in request.POST:
            site.enable_webkoders_pay = False

        if 'enable_direct_crypto' in request.POST:
            site.enable_direct_crypto = request.POST.get('enable_direct_crypto') in ('true', '1', 'on')
        elif 'usdt_trc20_wallet' in request.POST:
            site.enable_direct_crypto = False

        if 'enable_bangla_qr' in request.POST:
            site.enable_bangla_qr = request.POST.get('enable_bangla_qr') in ('true', '1', 'on')
        elif 'bangla_qr_merchant_name' in request.POST:
            site.enable_bangla_qr = False

        site.bangla_qr_merchant_name = request.POST.get('bangla_qr_merchant_name', getattr(site, 'bangla_qr_merchant_name', '')).strip()
        site.bangla_qr_merchant_number = request.POST.get('bangla_qr_merchant_number', getattr(site, 'bangla_qr_merchant_number', '')).strip()
        site.bangla_qr_instructions = request.POST.get('bangla_qr_instructions', getattr(site, 'bangla_qr_instructions', '')).strip()

        bangla_qr_url_input = request.POST.get('bangla_qr_image_url', '').strip()
        if bangla_qr_url_input != '':
            site.bangla_qr_image_url = bangla_qr_url_input

        if request.FILES.get('bangla_qr_file'):
            try:
                f = request.FILES['bangla_qr_file']
                ext = os.path.splitext(f.name)[1].lower() or '.png'
                filename = f"bangla_qr_{ts}{ext}"
                for d in (static_img_dir, staticfiles_img_dir, mediafiles_img_dir):
                    try:
                        os.makedirs(d, exist_ok=True)
                        f.seek(0)
                        file_path = os.path.join(d, filename)
                        with open(file_path, 'wb+') as dest:
                            dest.writelines(f.chunks())
                    except Exception as fe:
                        logger.warning("Could not write QR image to %s: %s", d, fe)
                # Also save default bangla_qr.png
                for d in (static_img_dir, staticfiles_img_dir, mediafiles_img_dir):
                    try:
                        f.seek(0)
                        file_path = os.path.join(d, f"bangla_qr{ext}")
                        with open(file_path, 'wb+') as dest:
                            dest.writelines(f.chunks())
                    except Exception as fe:
                        logger.warning("Could not write default QR image to %s: %s", d, fe)
                site.bangla_qr_image_url = f"/static/img/{filename}"
            except Exception as exc:
                logger.exception("Failed to process uploaded bangla_qr_file: %s", exc)
                messages.warning(request, f"QR Code image upload note: {exc}")

        # Email OTP & SMTP Settings
        if 'require_email_otp' in request.POST:
            site.require_email_otp = request.POST.get('require_email_otp') in ('true', '1', 'on')
        site.smtp_host = request.POST.get('smtp_host', getattr(site, 'smtp_host', '')).strip()
        site.smtp_port = int(request.POST.get('smtp_port', getattr(site, 'smtp_port', 587)) or 587)
        site.smtp_user = request.POST.get('smtp_user', getattr(site, 'smtp_user', '')).strip()
        site.smtp_password = request.POST.get('smtp_password', getattr(site, 'smtp_password', '')).strip()
        if 'smtp_use_tls' in request.POST:
            site.smtp_use_tls = request.POST.get('smtp_use_tls') in ('true', '1', 'on')
        if 'smtp_use_ssl' in request.POST:
            site.smtp_use_ssl = request.POST.get('smtp_use_ssl') in ('true', '1', 'on')
        site.smtp_from_email = request.POST.get('smtp_from_email', getattr(site, 'smtp_from_email', '')).strip() or 'VeloHoster <noreply@velohoster.com>'

        rate_val = request.POST.get('bdt_per_usd')
        if rate_val:
            try:
                site.bdt_per_usd = Decimal(str(rate_val).strip())
            except Exception:
                pass

        # Google OAuth & Gmail Login Settings
        if 'enable_google_login' in request.POST:
            site.enable_google_login = request.POST.get('enable_google_login') in ('true', '1', 'on')
        elif 'google_client_id' in request.POST:
            site.enable_google_login = False

        if 'google_client_id' in request.POST:
            site.google_client_id = request.POST.get('google_client_id', '').strip()
        if 'google_client_secret' in request.POST:
            site.google_client_secret = request.POST.get('google_client_secret', '').strip()

        # Important Notice Bar (Header Ticker) Settings
        if 'enable_notice_bar' in request.POST:
            site.enable_notice_bar = request.POST.get('enable_notice_bar') in ('true', '1', 'on')
        elif 'notice_bar_submitted' in request.POST or 'company_name' in request.POST:
            # Checkbox unchecked when form submitted
            site.enable_notice_bar = False

        if 'notice_bar_text' in request.POST:
            site.notice_bar_text = request.POST.get('notice_bar_text', '').strip()
        if 'notice_bar_link' in request.POST:
            site.notice_bar_link = request.POST.get('notice_bar_link', '').strip()
        if 'notice_bar_link_text' in request.POST:
            site.notice_bar_link_text = request.POST.get('notice_bar_link_text', '').strip()

        site.save()
        messages.success(request, "Website Settings, Email OTP & Payment Gateway Settings saved successfully!")
        return redirect_to_admin_tab('settings', request)

    # ── 10. SEND TEST EMAIL ───
    elif action_type == 'send_test_email':
        target_email = request.POST.get('test_email', '').strip() or request.user.email
        from accounts.otp_service import OTPService
        success, msg = OTPService.send_otp_email(
            to_email=target_email,
            otp_code='987654',
            first_name=request.user.first_name or 'Admin',
            purpose='registration'
        )
        if success:
            messages.success(request, f"Test OTP email sent successfully to {target_email}! Please check inbox or spam.")
        else:
            messages.error(request, f"Failed to send test email to {target_email}: {msg}")
        return redirect_to_admin_tab('save_site_settings', request)



    # ── 8. SUPPORT TICKET ACTIONS ─────────────────────────────────────────────
    elif action_type == 'ticket_action':
        ticket_id = request.POST.get('ticket_id')
        ticket = get_object_or_404(Ticket, id=ticket_id)
        sub_action = request.POST.get('sub_action', 'reply')

        if sub_action == 'reply':
            reply_text = request.POST.get('reply_message', '').strip()
            if not reply_text:
                messages.error(request, "Reply message cannot be empty.")
                return redirect_to_admin_tab('tickets', request)

            TicketMessage.objects.create(
                ticket=ticket,
                user=request.user,
                is_staff=True,
                message=reply_text,
            )
            ticket.status = Ticket.Status.ANSWERED
            ticket.last_reply_at = timezone.now()
            ticket.save(update_fields=['status', 'last_reply_at', 'updated_at'])
            messages.success(request, f"Staff reply posted to Ticket #{ticket.ticket_number} and marked as Answered!")

        elif sub_action == 'change_status':
            new_status = request.POST.get('status')
            if new_status in dict(Ticket.Status.choices):
                ticket.status = new_status
                ticket.save(update_fields=['status', 'updated_at'])
                messages.success(request, f"Ticket #{ticket.ticket_number} status updated to {ticket.get_status_display()}.")

        elif sub_action == 'change_priority':
            new_priority = request.POST.get('priority')
            if new_priority in dict(Ticket.Priority.choices):
                ticket.priority = new_priority
                ticket.save(update_fields=['priority', 'updated_at'])
                messages.success(request, f"Ticket #{ticket.ticket_number} priority updated to {ticket.get_priority_display()}.")

        elif sub_action == 'close':
            ticket.status = Ticket.Status.CLOSED
            ticket.save(update_fields=['status', 'updated_at'])
            messages.info(request, f"Ticket #{ticket.ticket_number} marked as CLOSED.")

    # ── 9. PROMO COUPONS / VOUCHERS ──────────────────────────────────────────
    elif action_type == 'add_coupon':
        code = request.POST.get('code', '').strip().upper()
        discount_type = request.POST.get('discount_type', Coupon.DiscountType.PERCENTAGE)
        discount_value = Decimal(request.POST.get('discount_value', '0.00'))
        min_order_amount = Decimal(request.POST.get('min_order_amount', '0.00'))
        max_discount_amount = request.POST.get('max_discount_amount')
        max_discount_amount = Decimal(max_discount_amount) if max_discount_amount else None
        max_uses = int(request.POST.get('max_uses', 0))
        valid_until_str = request.POST.get('valid_until', '').strip()
        valid_until = datetime.strptime(valid_until_str, '%Y-%m-%d') if valid_until_str else None
        is_active = request.POST.get('is_active', 'on') in ('on', '1', 'true')

        if not code or discount_value <= 0:
            messages.error(request, "Valid Coupon Code and Discount Value are required.")
            return redirect_to_admin_tab('settings', request)

        Coupon.objects.create(
            code=code,
            discount_type=discount_type,
            discount_value=discount_value,
            min_order_amount=min_order_amount,
            max_discount_amount=max_discount_amount,
            max_uses=max_uses,
            valid_until=valid_until,
            is_active=is_active,
        )
        messages.success(request, f"Promo code '{code}' created successfully!")

    elif action_type == 'delete_coupon':
        coupon_id = request.POST.get('coupon_id')
        Coupon.objects.filter(id=coupon_id).delete()
        messages.success(request, "Promo code deleted.")

    # ── 10. DAILY AUTOMATION MANUAL TRIGGER ──────────────────────────────────
    elif action_type == 'run_daily_automation':
        import io

        from django.core.management import call_command
        out = io.StringIO()
        call_command('run_daily_automation', stdout=out)
        res = out.getvalue()
        messages.success(request, "VeloHoster Daily Automation executed successfully!")

    return redirect_to_admin_tab(action_type, request)
