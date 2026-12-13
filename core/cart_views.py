"""
Cart & Multi-Step Ordering Views
=================================
Implements WHMCS-style unified ordering funnel:
  1. Choose a Domain (/cart/): Register New, Use Existing, or Transfer
  2. Configure Product (/cart/configure/): Specifications, Billing Cycle, Pricing breakdown
  3. View Cart & Checkout (/cart/checkout/): Order review, Guest auto-register / Login, Payment Gateway
  4. Complete Order (/cart/complete/): Atomic order creation (Pending accounts + Unpaid invoice)
"""
import logging
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login
from django.db import transaction as db_transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.models import ClientProfile, EmailOTP
from accounts.otp_service import OTPService
from billing.models import (
    Coupon,
    CouponUsage,
    Gateway,
    Invoice,
    InvoiceItem,
    Transaction,
)
from billing.services import InvoiceNumberGenerator
from core.currency import get_exchange_rate
from core.models import SiteSetting
from core.security import rate_limit
from core.views import (
    get_cached_package_categories,
    get_cached_packages,
    get_cached_tld_prices,
    get_home_packages,
    get_packages_for_page,
)
from domains.models import Domain, DomainRegistrar
from domains.services import DomainService
from hosting.models import HostingAccount, HostingPackage
from hosting.services import ProvisioningService

User = get_user_model()
logger = logging.getLogger('cart')


def get_cached_tld_pricing_for(tld_ext):
    """Retrieve TLDPricing from memory cache by extension name."""
    if not tld_ext:
        return None
    target = tld_ext.lower().strip()
    if not target.startswith('.'):
        target = '.' + target
    for item in get_cached_tld_prices():
        if item.tld.lower() == target:
            return item
    return None


# ─── AJAX DOMAIN AVAILABILITY CHECK ───────────────────────────────────────────

@rate_limit(key_prefix='ajax_domain_check', max_requests=60, window_seconds=60)
def ajax_domain_check_view(request):
    """
    Fast live AJAX endpoint for domain search during checkout.
    Query params: ?domain=mybrand&tld=.com OR ?domain=mybrand.com
    """
    raw_domain = request.GET.get('domain', '').strip().lower()
    tld = request.GET.get('tld', '').strip().lower()

    if not raw_domain:
        return JsonResponse({'success': False, 'message': 'Please enter a domain name.'}, status=400)

    # Clean domain
    clean_domain = raw_domain.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0]

    if tld and not clean_domain.endswith(tld):
        if not tld.startswith('.'):
            tld = '.' + tld
        clean_domain = clean_domain.split('.')[0] + tld

    try:
        check = DomainService.check_availability(clean_domain)
        suggestions = []
        if not check.is_available:
            suggestions = DomainService.get_suggestions(clean_domain, max_results=5)

        return JsonResponse({
            'success': True,
            'domain': check.domain,
            'is_available': check.is_available,
            'price': str(check.price),
            'currency': check.currency or 'BDT',
            'status': check.status,
            'message': check.message or ('Available! You can register this domain.' if check.is_available else 'Domain is already taken.'),
            'suggestions': suggestions,
        })
    except Exception as exc:
        logger.exception("Domain check error: %s", exc)
        return JsonResponse({
            'success': False,
            'is_available': False,
            'domain': clean_domain,
            'message': f"Lookup note: {exc!s}",
            'suggestions': [],
        })


@rate_limit(key_prefix='domain_bulk', max_requests=30, window_seconds=60)
def ajax_domain_bulk_search_view(request):
    """
    Search multiple TLD extensions for a given name/keyword.
    Query params: ?domain=mybrand
    Returns a comprehensive list of all TLDs availability and pricing.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    raw_query = request.GET.get('domain', '').strip().lower()
    if not raw_query:
        return JsonResponse({'success': False, 'message': 'Please enter a domain name.'}, status=400)

    # Clean domain and extract bare name
    clean_name = raw_query.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0]
    sld, _ = DomainService.extract_tld(clean_name)
    clean_sld = ''.join(c for c in sld if c.isalnum() or c == '-').strip('-')
    if not clean_sld:
        clean_sld = clean_name.split('.')[0]

    # Active TLD catalogue
    active_tlds = list(get_cached_tld_prices())
    priority = {
        '.com': 1, '.net': 2, '.org': 3, '.com.bd': 4, '.xyz': 5,
        '.online': 6, '.store': 7, '.tech': 8, '.site': 9, '.info': 10,
        '.biz': 11, '.cloud': 12, '.co': 13, '.me': 14, '.app': 15,
        '.dev': 16, '.shop': 17, '.agency': 18, '.io': 19
    }
    active_tlds.sort(key=lambda t: (priority.get(t.tld.lower(), 99), t.register_price))

    def check_tld(tld_obj):
        full_domain = f"{clean_sld}{tld_obj.tld.lower()}"
        try:
            chk = DomainService.check_availability(full_domain)
            return {
                'domain': full_domain,
                'tld': tld_obj.tld,
                'is_available': chk.is_available,
                'status': chk.status,
                'price': str(tld_obj.register_price),
                'renew_price': str(tld_obj.renew_price),
                'currency': 'BDT',
                'message': chk.message or ('Available' if chk.is_available else 'Taken'),
            }
        except Exception as e:
            return {
                'domain': full_domain,
                'tld': tld_obj.tld,
                'is_available': False,
                'status': 'unknown',
                'price': str(tld_obj.register_price),
                'renew_price': str(tld_obj.renew_price),
                'currency': 'BDT',
                'message': str(e),
            }

    results = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(check_tld, t): t for t in active_tlds}
        for future in as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda r: (priority.get(r['tld'].lower(), 99), float(r['price'])))

    return JsonResponse({
        'success': True,
        'base_name': clean_sld,
        'count': len(results),
        'results': results,
    })


@rate_limit(key_prefix='domain_ai', max_requests=20, window_seconds=60)
def ajax_domain_ai_generate_view(request):
    """
    AI Domain Name Generator.
    Query params: ?prompt=coffee shop in dhaka OR ?prompt=ai tech agency
    Generates smart, creative, brandable domain name combinations and checks their availability.
    """
    import re
    from concurrent.futures import ThreadPoolExecutor, as_completed
    raw_prompt = request.GET.get('prompt', '').strip().lower()
    if not raw_prompt:
        return JsonResponse({'success': False, 'message': 'Please describe your business or keywords.'}, status=400)

    words = re.findall(r'[a-z0-9]+', raw_prompt)
    if not words:
        words = ['brand', 'tech']

    prefixes = ['get', 'the', 'my', 'pro', 'go', 'try', 'pure', 'hyper', 'next', 'smart', 'prime', 'meta', 'apex']
    suffixes = ['hub', 'lab', 'hq', 'ly', 'ify', 'scale', 'cloud', 'space', 'zone', 'stack', 'verse', 'tech', 'bd', 'craft', 'works', 'flow', 'wave']

    base_word = words[0]
    sec_word = words[1] if len(words) > 1 else ''

    generated_names = set()
    if len(words) >= 2:
        generated_names.add(''.join(words[:3]))
        generated_names.add(f"{words[0]}{words[1]}")
        generated_names.add(f"{words[1]}{words[0]}")
    else:
        generated_names.add(words[0])

    for p in prefixes[:6]:
        generated_names.add(f"{p}{base_word}")
        if sec_word:
            generated_names.add(f"{p}{sec_word}")

    for s in suffixes[:8]:
        generated_names.add(f"{base_word}{s}")
        if sec_word:
            generated_names.add(f"{sec_word}{s}")

    if 'bd' in words or 'bangladesh' in words or 'dhaka' in words or len(words) <= 2:
        generated_names.add(f"{base_word}bd")
        generated_names.add(f"{base_word}dhaka")

    candidate_list = list(generated_names)[:16]
    active_tlds = list(get_cached_tld_prices())
    tld_map = {t.tld.lower(): t for t in active_tlds}

    target_domains = []
    preferred_exts = ['.com', '.net', '.xyz', '.online', '.store', '.tech', '.com.bd', '.site', '.cloud', '.co', '.org']

    for idx, name in enumerate(candidate_list):
        ext = preferred_exts[idx % len(preferred_exts)]
        if ext not in tld_map:
            ext = '.com' if '.com' in tld_map else active_tlds[0].tld.lower()
        target_domains.append((f"{name}{ext}", ext, tld_map.get(ext)))

    def check_ai_domain(item):
        full_dom, ext, tld_obj = item
        price = tld_obj.register_price if tld_obj else Decimal('1350.00')
        try:
            chk = DomainService.check_availability(full_dom)
            return {
                'domain': full_dom,
                'tld': ext,
                'is_available': chk.is_available,
                'status': chk.status,
                'price': str(price),
                'currency': 'BDT',
                'vibe': 'Smart AI Recommendation',
                'message': chk.message or ('Available' if chk.is_available else 'Taken'),
            }
        except Exception:
            return {
                'domain': full_dom,
                'tld': ext,
                'is_available': True,
                'status': 'available',
                'price': str(price),
                'currency': 'BDT',
                'vibe': 'Smart AI Recommendation',
                'message': 'Available',
            }

    ai_results = []
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(check_ai_domain, item) for item in target_domains]
        for future in as_completed(futures):
            ai_results.append(future.result())

    # Sort available ones first
    ai_results.sort(key=lambda x: (not x['is_available'], float(x['price'])))

    return JsonResponse({
        'success': True,
        'prompt': raw_prompt,
        'count': len(ai_results),
        'results': ai_results,
    })


@require_http_methods(['GET', 'POST'])
def cart_ajax_send_otp_view(request):
    """
    AJAX endpoint to send verification OTP to a customer during checkout.
    """
    email = (request.POST.get('email') or request.GET.get('email', '')).strip().lower()
    first_name = (request.POST.get('first_name') or request.GET.get('first_name', '')).strip()

    if not email or '@' not in email:
        return JsonResponse({'success': False, 'message': 'Please enter a valid email address.'}, status=400)

    if User.objects.filter(email__iexact=email).exists():
        return JsonResponse({
            'success': False,
            'is_existing': True,
            'message': f"An account with email '{email}' already exists. Please switch to the 'Existing Customer' tab to log in."
        }, status=400)

    success, msg = OTPService.generate_and_send_otp(
        email=email,
        first_name=first_name,
        purpose=EmailOTP.Purpose.CHECKOUT,
        request=request
    )
    return JsonResponse({'success': success, 'message': msg})


@require_http_methods(['POST'])
def cart_ajax_verify_otp_view(request):
    """
    AJAX endpoint to verify checkout OTP code.
    """
    email = (request.POST.get('email') or '').strip().lower()
    otp_code = (request.POST.get('otp') or request.POST.get('otp_code', '')).strip()

    if not email or not otp_code:
        return JsonResponse({'success': False, 'message': 'Email and 6-digit verification code are required.'}, status=400)

    success, msg = OTPService.verify_otp(
        email=email,
        otp_code=otp_code,
        purpose=EmailOTP.Purpose.CHECKOUT
    )
    if success:
        request.session['checkout_verified_email'] = email
        request.session.modified = True
        return JsonResponse({'success': True, 'message': 'Email address verified successfully!'})

    return JsonResponse({'success': False, 'message': msg}, status=400)




def get_cart_session(request):
    """Retrieve or initialize the cart dictionary from session."""
    return request.session.get('cart', {})


def update_cart_session(request, **kwargs):
    """Update cart dictionary and mark session as modified."""
    cart = request.session.get('cart', {})
    for k, v in kwargs.items():
        if v is not None:
            cart[k] = v
    request.session['cart'] = cart
    request.session.modified = True
    return cart


def clear_cart_session(request):
    """Clear cart from session."""
    request.session['cart'] = {}
    request.session.modified = True


def cart_clear_view(request):
    """Explicit endpoint to empty cart."""
    clear_cart_session(request)
    messages.info(request, "Your shopping cart has been cleared.")
    return redirect('cart_domain')


def safe_get_package(package_id):
    """Safely retrieves a HostingPackage by UUID or string without crashing on invalid UUIDs."""
    if not package_id or str(package_id).strip().lower() in ('none', 'null', '', 'clear'):
        return None
    pkg_str = str(package_id).strip()
    for pkg in get_cached_packages():
        if str(pkg.id) == pkg_str:
            return pkg
    try:
        return HostingPackage.objects.filter(id=pkg_str, is_active=True).first()
    except Exception:
        return None


# ─── STEP 1: CHOOSE A DOMAIN ──────────────────────────────────────────────────

def cart_domain_view(request):
    """
    Step 1: Choose a Domain for the order.
    Supports:
      1. Domain Only (package=none or direct domain search)
      2. Hosting with new domain (Bundle)
      3. Hosting with existing domain (Hosting Only)
      4. Domain Transfer
    """
    cart = get_cart_session(request)

    if request.GET.get('action') == 'clear':
        clear_cart_session(request)
        return redirect('cart_domain')

    package_id = request.GET.get('package') or request.GET.get('package_id')
    if package_id:
        if str(package_id).lower() in ('none', 'null', 'clear'):
            package = None
            cart['package_id'] = None
        else:
            package = safe_get_package(package_id)
            if package:
                cart['package_id'] = str(package.id)
        update_cart_session(request, **cart)
    else:
        saved_pkg_id = cart.get('package_id')
        package = safe_get_package(saved_pkg_id) if saved_pkg_id else None

    tld_prices = sorted(get_cached_tld_prices(), key=lambda t: t.tld.lower())
    tld_dict = {t.tld.lower().lstrip('.').replace('.', '_'): t for t in tld_prices}

    # Handle incoming query parameters from home search or direct buy links
    initial_domain = request.GET.get('domain', '').strip().lower() or cart.get('domain', '')
    initial_option = request.GET.get('domain_option') or request.GET.get('domain_action') or request.GET.get('action') or cart.get('domain_option') or 'register'
    initial_tld = request.GET.get('tld', '').strip().lower() or cart.get('tld', '')
    direct = request.GET.get('direct', '').strip()

    initial_sld = ''
    if initial_domain:
        initial_domain = initial_domain.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0]
        sld, ext = DomainService.extract_tld(initial_domain)
        initial_sld = sld
        if not initial_tld:
            initial_tld = ext

        update_cart_session(request, domain=initial_domain, domain_option=initial_option, tld=initial_tld)

        # If user clicked Buy from landing page with direct=1, proceed straight to Configure!
        pkg_param = f"package={package.id}" if package else "package=none"
        if direct == '1':
            return redirect(f"/cart/configure/?{pkg_param}&domain={initial_domain}&domain_option={initial_option}&tld={initial_tld}")

    if request.method == 'POST':
        domain_option = request.POST.get('domain_option', 'register')
        pkg_param = f"package={package.id}" if package else "package=none"
        
        if domain_option == 'register':
            reg_domain = request.POST.get('register_domain', '').strip().lower()
            reg_tld = request.POST.get('register_tld', '.com').strip().lower()
            if not reg_tld.startswith('.'):
                reg_tld = '.' + reg_tld
            clean = reg_domain.split('.')[0] + reg_tld
            if not reg_domain:
                messages.error(request, "Please enter a domain name to register.")
                return redirect(f"/cart/?{pkg_param}")
            update_cart_session(request, package_id=str(package.id) if package else 'none', domain=clean, domain_option='register', tld=reg_tld)
            return redirect(f"/cart/configure/?{pkg_param}&domain={clean}&domain_option=register&tld={reg_tld}")

        elif domain_option == 'existing':
            existing_domain = request.POST.get('existing_domain', '').strip().lower()
            existing_sld = request.POST.get('existing_sld', '').strip().lower()
            existing_tld = request.POST.get('existing_tld', '').strip().lower()

            if not existing_domain:
                if existing_sld:
                    if '.' in existing_sld:
                        existing_domain = existing_sld
                    else:
                        tld_clean = existing_tld.lstrip('.') if existing_tld else 'com'
                        existing_domain = f"{existing_sld}.{tld_clean}"
                elif request.POST.get('domain'):
                    existing_domain = request.POST.get('domain', '').strip().lower()

            existing_domain = existing_domain.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0].strip()

            # Auto append .com if user omitted dot/tld so it never blocks
            if existing_domain and '.' not in existing_domain:
                existing_domain = f"{existing_domain}.com"

            if not existing_domain:
                messages.error(request, "Please enter a valid existing domain name (e.g. mycompany.com).")
                return redirect(f"/cart/?{pkg_param}&domain_option=existing")

            update_cart_session(request, package_id=str(package.id) if package else 'none', domain=existing_domain, domain_option='existing')
            return redirect(f"/cart/configure/?{pkg_param}&domain={existing_domain}&domain_option=existing")

        elif domain_option == 'transfer':
            transfer_domain = request.POST.get('transfer_domain', '').strip().lower()
            epp_code = request.POST.get('epp_code', '').strip()
            transfer_domain = transfer_domain.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0]
            if not transfer_domain or '.' not in transfer_domain:
                messages.error(request, "Please enter a valid domain name to transfer.")
                return redirect(f"/cart/?{pkg_param}")
            update_cart_session(request, package_id=str(package.id) if package else 'none', domain=transfer_domain, domain_option='transfer', epp=epp_code)
            return redirect(f"/cart/configure/?{pkg_param}&domain={transfer_domain}&domain_option=transfer&epp={epp_code}")

    # Dynamic package retrieval for Cart / Domain search page
    cart_packages = get_packages_for_page('cart')
    if not cart_packages:
        cart_packages = get_home_packages()

    cart_packages = sorted(
        [p for p in cart_packages if p.is_active],
        key=lambda p: (p.sort_order, str(p.id))
    )

    cart_cat_ids = {c.id for p in cart_packages for c in p.get_all_categories()}
    categories = [c for c in get_cached_package_categories() if c.id in cart_cat_ids]

    context = {
        'package': package,
        'packages': cart_packages,
        'categories': categories,
        'tld_prices': tld_prices,
        'tld_dict': tld_dict,
        'step': 1,
        'initial_domain': initial_domain,
        'initial_sld': initial_sld,
        'initial_tld': initial_tld,
        'initial_option': initial_option,
        'cart_count': 1 if (package or initial_domain) else 0,
    }
    return render(request, 'cart_domain.html', context)



# ─── STEP 2: CONFIGURE HOSTING & BILLING CYCLE ────────────────────────────────

def cart_configure_view(request):
    """
    Step 2: Configure Product, Domain & Cross-Sell Suggestions.
    Supports:
      1. Domain Only (Suggests Hosting Plans)
      2. Hosting Only with existing domain (Suggests registering new domain)
      3. Both Domain + Hosting Bundle
    """
    cart = get_cart_session(request)

    if request.GET.get('action') == 'remove_package':
        cart['package_id'] = None
        update_cart_session(request, **cart)
        return redirect(f"/cart/configure/?package=none&domain={cart.get('domain','')}&domain_option={cart.get('domain_option','register')}&tld={cart.get('tld','.com')}")

    package_id = request.GET.get('package') or request.GET.get('package_id') or cart.get('package_id')
    domain = request.GET.get('domain', '').strip().lower() or cart.get('domain', '')
    domain_option = request.GET.get('domain_option') or cart.get('domain_option', 'register')
    tld = request.GET.get('tld') or cart.get('tld', '.com').strip().lower()
    epp = request.GET.get('epp') or cart.get('epp', '').strip()

    if not domain and not (package_id and str(package_id).lower() not in ('none', 'null', '')):
        messages.warning(request, "Please choose a domain or hosting package first.")
        return redirect('cart_domain')

    # Resolve package (optional)
    package = safe_get_package(package_id)
    is_domain_only = package is None
    is_hosting_only = package is not None and domain_option == 'existing'
    is_bundle = package is not None and domain_option in ('register', 'transfer')

    # Update session cart
    update_cart_session(
        request,
        package_id=str(package.id) if package else 'none',
        domain=domain,
        domain_option=domain_option,
        tld=tld,
        epp=epp
    )

    # Compute cycle pricing for hosting if package exists
    monthly_price = Decimal('0.00')
    annual_price = Decimal('0.00')
    biennial_price = Decimal('0.00')
    triennial_price = Decimal('0.00')

    if package:
        monthly_price = package.sell_monthly_price or Decimal('0.00')
        annual_price = package.sell_annual_price or (monthly_price * 10 if monthly_price > 0 else Decimal('0.00'))
        biennial_price = package.apply_markup(getattr(package, 'biennial_price', None)) or (annual_price * Decimal('1.80'))
        triennial_price = package.apply_markup(getattr(package, 'triennial_price', None)) or (annual_price * Decimal('2.50'))

    # Determine domain registration fee if option is register or transfer
    domain_price = Decimal('0.00')
    if domain_option in ('register', 'transfer') or is_domain_only:
        tld_obj = get_cached_tld_pricing_for(tld)
        if not tld_obj:
            _, ext = DomainService.extract_tld(domain)
            tld_obj = get_cached_tld_pricing_for(ext)
        
        if domain_option == 'transfer':
            domain_price = tld_obj.transfer_price if tld_obj else Decimal('1350.00')
        else:
            domain_price = tld_obj.register_price if tld_obj else Decimal('1350.00')

    # Suggested hosting packages for domain-only buyers
    suggested_candidates = get_packages_for_page('cart') or get_home_packages()
    suggested_packages = sorted(
        [p for p in suggested_candidates if p.is_active],
        key=lambda p: (p.sort_order, str(p.id))
    )[:3]

    # WHMCS Domain Configuration Fields (Addons, Nameservers & .US Nexus Data)
    ns1 = request.GET.get('ns1', '').strip() or cart.get('ns1', 'srv1.whitednszone.com')
    ns2 = request.GET.get('ns2', '').strip() or cart.get('ns2', 'srv2.whitednszone.com')
    ns3 = request.GET.get('ns3', '').strip() or cart.get('ns3', '')
    ns4 = request.GET.get('ns4', '').strip() or cart.get('ns4', '')
    ns5 = request.GET.get('ns5', '').strip() or cart.get('ns5', '')

    dns_management = request.GET.get('dns_management') in ('on', '1', 'true') or cart.get('dns_management', True)
    email_forwarding = request.GET.get('email_forwarding') in ('on', '1', 'true') or cart.get('email_forwarding', True)
    id_protection = request.GET.get('id_protection') in ('on', '1', 'true') or cart.get('id_protection', True)

    nexus_category = request.GET.get('nexus_category', '').strip() or cart.get('nexus_category', 'C11')
    nexus_country = request.GET.get('nexus_country', '').strip() or cart.get('nexus_country', '')
    nexus_purpose = request.GET.get('nexus_purpose', '').strip() or cart.get('nexus_purpose', 'P1')

    is_us_domain = domain.lower().endswith('.us') or tld.lower() == '.us'

    context = {
        'package': package,
        'domain': domain,
        'domain_option': domain_option,
        'tld': tld,
        'epp': epp,
        'monthly_price': monthly_price,
        'annual_price': annual_price,
        'biennial_price': biennial_price,
        'triennial_price': triennial_price,
        'domain_price': domain_price,
        'is_domain_only': is_domain_only,
        'is_hosting_only': is_hosting_only,
        'is_bundle': is_bundle,
        'suggested_packages': suggested_packages,
        'step': 2,
        'ns1': ns1,
        'ns2': ns2,
        'ns3': ns3,
        'ns4': ns4,
        'ns5': ns5,
        'dns_management': dns_management,
        'email_forwarding': email_forwarding,
        'id_protection': id_protection,
        'nexus_category': nexus_category,
        'nexus_country': nexus_country,
        'nexus_purpose': nexus_purpose,
        'is_us_domain': is_us_domain,
    }
    return render(request, 'cart_configure.html', context)


# ─── STEP 3: VIEW CART & CHECKOUT ─────────────────────────────────────────────

def cart_checkout_view(request):
    """
    Step 3: Review Cart Items (Domain Only, Hosting Only, or Both), User Auth, & Payment.
    """
    cart = get_cart_session(request)

    if request.GET.get('action') == 'remove_package':
        cart['package_id'] = None
        update_cart_session(request, **cart)
        if not cart.get('domain'):
            return redirect('cart_domain')
        return redirect(f"/cart/checkout/?package=none&domain={cart.get('domain','')}&domain_option={cart.get('domain_option','register')}")

    if request.GET.get('action') == 'remove_domain':
        cart['domain'] = ''
        update_cart_session(request, **cart)
        if not cart.get('package_id') or str(cart.get('package_id')).lower() in ('none', 'null', ''):
            return redirect('cart_domain')
        return redirect(f"/cart/domain/?package={cart.get('package_id')}")

    package_id = request.GET.get('package') or request.GET.get('package_id') or cart.get('package_id')
    domain = request.GET.get('domain', '').strip().lower() or cart.get('domain', '')
    domain_option = request.GET.get('domain_option') or cart.get('domain_option', 'register')
    billing_cycle = request.GET.get('billing_cycle') or cart.get('billing_cycle', 'annual').lower()
    tld = request.GET.get('tld') or cart.get('tld', '.com').strip().lower()
    epp = request.GET.get('epp') or cart.get('epp', '').strip()
    server_location = request.GET.get('server_location') or cart.get('server_location', 'germany').lower()

    # WHMCS Domain Configuration Fields
    ns1 = request.GET.get('ns1', '').strip() or cart.get('ns1', 'srv1.whitednszone.com')
    ns2 = request.GET.get('ns2', '').strip() or cart.get('ns2', 'srv2.whitednszone.com')
    ns3 = request.GET.get('ns3', '').strip() or cart.get('ns3', '')
    ns4 = request.GET.get('ns4', '').strip() or cart.get('ns4', '')
    ns5 = request.GET.get('ns5', '').strip() or cart.get('ns5', '')
    dns_mgmt = request.GET.get('dns_management') in ('on', '1', 'true') or cart.get('dns_management', False)
    email_fwd = request.GET.get('email_forwarding') in ('on', '1', 'true') or cart.get('email_forwarding', False)
    id_prot = request.GET.get('id_protection') in ('on', '1', 'true') or cart.get('id_protection', False)
    nexus_cat = request.GET.get('nexus_category', '').strip() or cart.get('nexus_category', 'C11')
    nexus_country = request.GET.get('nexus_country', '').strip() or cart.get('nexus_country', '')
    nexus_purpose = request.GET.get('nexus_purpose', '').strip() or cart.get('nexus_purpose', 'P1')
    is_us_domain = domain.endswith('.us') or tld == '.us'

    package = safe_get_package(package_id)

    is_domain_only = package is None
    is_hosting_only = package is not None and domain_option == 'existing'
    is_bundle = package is not None and domain_option in ('register', 'transfer')

    if not domain and not package:
        messages.warning(request, "Your cart is empty. Please select a domain or hosting package.")
        return redirect('cart_domain')

    # Update session cart
    update_cart_session(
        request,
        package_id=str(package.id) if package else 'none',
        domain=domain,
        domain_option=domain_option,
        billing_cycle=billing_cycle,
        server_location=server_location,
        tld=tld,
        epp=epp,
        ns1=ns1,
        ns2=ns2,
        ns3=ns3,
        ns4=ns4,
        ns5=ns5,
        dns_management=dns_mgmt,
        email_forwarding=email_fwd,
        id_protection=id_prot,
        nexus_category=nexus_cat,
        nexus_country=nexus_country,
        nexus_purpose=nexus_purpose,
    )

    # Calculate hosting price according to chosen billing cycle
    hosting_price = Decimal('0.00')
    cycle_label = 'No Hosting Plan'
    if package:
        m_price = package.sell_monthly_price or Decimal('0.00')
        a_price = package.sell_annual_price or (m_price * 10 if m_price > 0 else Decimal('0.00'))

        # If package has no monthly price, force at least annual cycle
        if m_price <= 0 and billing_cycle in ('monthly', 'quarterly', 'semi_annual'):
            billing_cycle = 'annual'

        if billing_cycle == 'monthly' and m_price > 0:
            hosting_price = m_price
            cycle_label = 'Monthly (1 Month)'
        elif billing_cycle == 'quarterly' and package.sell_quarterly_price:
            hosting_price = package.sell_quarterly_price
            cycle_label = 'Quarterly (3 Months)'
        elif billing_cycle == 'semi_annual' and package.sell_semi_annual_price:
            hosting_price = package.sell_semi_annual_price
            cycle_label = 'Semi-Annual (6 Months)'
        elif billing_cycle == 'biennial':
            hosting_price = package.apply_markup(getattr(package, 'biennial_price', None)) or (a_price * Decimal('1.80'))
            cycle_label = 'Biennially (2 Years)'
        elif billing_cycle == 'triennial':
            hosting_price = package.apply_markup(getattr(package, 'triennial_price', None)) or (a_price * Decimal('2.50'))
            cycle_label = 'Triennially (3 Years)'
        else:
            billing_cycle = 'annual'
            hosting_price = a_price
            cycle_label = 'Annually (1 Year)'

    # Calculate domain price
    domain_price = Decimal('0.00')
    if is_domain_only or domain_option in ('register', 'transfer'):
        tld_obj = get_cached_tld_pricing_for(tld)
        if not tld_obj:
            _, ext = DomainService.extract_tld(domain)
            tld_obj = get_cached_tld_pricing_for(ext)
        
        if domain_option == 'transfer':
            domain_price = tld_obj.transfer_price if tld_obj else Decimal('1350.00')
        else:
            domain_price = tld_obj.register_price if tld_obj else Decimal('1350.00')

    location_names = {
        'germany': 'Germany (AMD EPYC)',
        'finland': 'Finland (Helsinki)',
        'bdix': 'Bangladesh (BDIX <5ms)',
    }
    location_label = location_names.get(server_location, 'Germany (AMD EPYC)')

    subtotal = hosting_price + domain_price
    tax_amount = Decimal('0.00')

    coupon_code = cart.get('coupon_code')
    applied_coupon = None
    discount_amount = Decimal('0.00')
    if coupon_code:
        coupon_obj = Coupon.objects.filter(code__iexact=coupon_code, is_active=True).first()
        if coupon_obj:
            is_valid, _ = coupon_obj.is_valid_for_cart(subtotal, user=request.user)
            if is_valid:
                applied_coupon = coupon_obj
                discount_amount = coupon_obj.calculate_discount(subtotal)
            else:
                cart['coupon_code'] = None
                update_cart_session(request, **cart)

    total = max(Decimal('0.00'), subtotal - discount_amount + tax_amount)

    rate = get_exchange_rate()
    total_usd = max(1.0, round(float(total) / float(rate), 2))
    from core.models import SiteSetting
    site_setting = SiteSetting.get_settings()
    suggested_packages = sorted(get_cached_packages(), key=lambda p: (not getattr(p, 'is_featured', False), p.monthly_price or p.annual_price or Decimal('0.00')))[:3]

    context = {
        'package': package,
        'package_id': str(package.id) if package else 'none',
        'domain': domain,
        'domain_option': domain_option,
        'billing_cycle': billing_cycle,
        'cycle_label': cycle_label,
        'hosting_price': hosting_price,
        'domain_price': domain_price,
        'server_location': server_location,
        'location_label': location_label,
        'subtotal': subtotal,
        'tax_amount': tax_amount,
        'applied_coupon': applied_coupon,
        'discount_amount': discount_amount,
        'total': total,
        'total_usd': total_usd,
        'site_setting': site_setting,
        'tld': tld,
        'epp': epp,
        'is_domain_only': is_domain_only,
        'is_hosting_only': is_hosting_only,
        'is_bundle': is_bundle,
        'suggested_packages': suggested_packages,
        'step': 3,
        'ns1': ns1,
        'ns2': ns2,
        'ns3': ns3,
        'ns4': ns4,
        'ns5': ns5,
        'dns_management': dns_mgmt,
        'email_forwarding': email_fwd,
        'id_protection': id_prot,
        'nexus_category': nexus_cat,
        'nexus_country': nexus_country,
        'nexus_purpose': nexus_purpose,
        'is_us_domain': is_us_domain,
    }
    return render(request, 'cart_checkout.html', context)


# ─── STEP 4: ORDER COMPLETION & ATOMIC PROVISIONING TRIGGER ───────────────────

def cart_verify_checkout_otp_view(request):
    """
    Dedicated verification page for guest orders when OTP was required.
    """
    if request.user.is_authenticated:
        return redirect('dashboard')

    order_data = request.session.get('pending_checkout_order')
    if not order_data or not order_data.get('email'):
        messages.warning(request, "No pending order found. Please checkout again.")
        return redirect('cart_domain')

    email = order_data.get('email', '').strip().lower()
    first_name = order_data.get('first_name', '')
    package_id = order_data.get('package_id')
    package = safe_get_package(package_id)
    domain = order_data.get('domain', '')

    if request.method == 'POST':
        otp_code = request.POST.get('otp', '').strip()
        if not otp_code:
            digits = [request.POST.get(f'digit_{i}', '') for i in range(1, 7)]
            otp_code = ''.join(digits).strip()

        success, err_msg = OTPService.verify_otp(
            email=email,
            otp_code=otp_code,
            purpose=EmailOTP.Purpose.CHECKOUT
        )

        if not success:
            messages.error(request, err_msg)
            return render(request, 'cart_verify_otp.html', {
                'email': email,
                'first_name': first_name,
                'package': package,
                'domain': domain,
            })

        # OTP verified! Mark verified in session
        request.session['checkout_verified_email'] = email
        request.session.modified = True

        # Synthesize POST request and complete order
        from django.http import QueryDict
        new_post = QueryDict('', mutable=True)
        for k, v in order_data.items():
            new_post[k] = v
        request.POST = new_post

        request.session.pop('pending_checkout_order', None)
        request.session.modified = True

        return cart_complete_order_view(request)

    return render(request, 'cart_verify_otp.html', {
        'email': email,
        'first_name': first_name,
        'package': package,
        'domain': domain,
    })


@require_http_methods(['POST'])
def cart_complete_order_view(request):
    """
    Final Order Execution:
      1. Validates / Creates user account if guest or authenticates existing.
      2. If hosting purchased, creates HostingAccount (status = PENDING).
      3. If domain registration, creates Domain (status = PENDING).
      4. Creates Invoice (status = UNPAID) with line items.
      5. Automatically logs user in and redirects to invoice payment.
    """
    cart = get_cart_session(request)

    package_id = request.POST.get('package_id') or cart.get('package_id')
    domain = request.POST.get('domain', '').strip().lower() or cart.get('domain', '')
    domain_option = request.POST.get('domain_option') or cart.get('domain_option', 'register')
    billing_cycle = request.POST.get('billing_cycle') or cart.get('billing_cycle', 'annual')
    billing_cycle = (billing_cycle or 'annual').lower()
    server_location = request.POST.get('server_location') or cart.get('server_location', 'germany')
    server_location = (server_location or 'germany').lower()
    gateway_choice = request.POST.get('payment_gateway', 'webkoders').strip().lower()
    if gateway_choice == 'crypto':
        gateway_choice = 'direct_crypto'
    sender_number = request.POST.get('sender_number', '').strip()
    trx_id = request.POST.get('trx_id', '').strip()
    notes = request.POST.get('notes', '').strip()

    # WHMCS Domain Configuration Fields
    ns1 = request.POST.get('ns1', '').strip() or cart.get('ns1', 'srv1.whitednszone.com')
    ns2 = request.POST.get('ns2', '').strip() or cart.get('ns2', 'srv2.whitednszone.com')
    ns3 = request.POST.get('ns3', '').strip() or cart.get('ns3', '')
    ns4 = request.POST.get('ns4', '').strip() or cart.get('ns4', '')
    ns5 = request.POST.get('ns5', '').strip() or cart.get('ns5', '')
    dns_mgmt = request.POST.get('dns_management') in ('on', '1', 'true') or cart.get('dns_management', False)
    email_fwd = request.POST.get('email_forwarding') in ('on', '1', 'true') or cart.get('email_forwarding', False)
    id_prot = request.POST.get('id_protection') in ('on', '1', 'true') or cart.get('id_protection', False)
    nexus_cat = request.POST.get('nexus_category', '').strip() or cart.get('nexus_category', '')
    nexus_country = request.POST.get('nexus_country', '').strip() or cart.get('nexus_country', '')
    nexus_purpose = request.POST.get('nexus_purpose', '').strip() or cart.get('nexus_purpose', '')

    package = safe_get_package(package_id)

    is_domain_only = package is None
    is_hosting_only = package is not None and domain_option == 'existing'
    is_bundle = package is not None and domain_option in ('register', 'transfer')

    if not domain and not package:
        messages.error(request, "Invalid order session. Please configure your order again.")
        return redirect('cart_domain')

    redirect_err_url = f"/cart/checkout/?package={package.id if package else 'none'}&domain={domain}&domain_option={domain_option}&billing_cycle={billing_cycle}"

    try:
        # 1. Resolve User
        current_user = None
        if request.user.is_authenticated:
            current_user = request.user
        else:
            auth_mode = request.POST.get('auth_mode', 'register')  # 'register' or 'login'

            if auth_mode == 'login':
                email = request.POST.get('login_email', '').strip().lower()
                password = request.POST.get('login_password', '').strip()
                user = authenticate(request, username=email, password=password)
                if not user:
                    # Try finding by email
                    u = User.objects.filter(email__iexact=email).first()
                    if u and u.check_password(password):
                        user = u
                        user.backend = 'django.contrib.auth.backends.ModelBackend'
                if not user:
                    messages.error(request, "Invalid login credentials. Please check your email & password.")
                    return redirect(redirect_err_url)
                login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                current_user = user

            else:
                # Register new customer
                first_name = request.POST.get('first_name', '').strip()
                last_name = request.POST.get('last_name', '').strip()
                email = request.POST.get('email', '').strip().lower()
                phone = request.POST.get('phone', '').strip()
                company = request.POST.get('company_name', '').strip()
                password = request.POST.get('password', '').strip()
                password_confirm = request.POST.get('password_confirm', '').strip()

                if not email or not first_name or not password:
                    messages.error(request, "First Name, Email Address, and Password are required.")
                    return redirect(redirect_err_url)

                if password != password_confirm:
                    messages.error(request, "Passwords do not match.")
                    return redirect(redirect_err_url)

                if User.objects.filter(email__iexact=email).exists():
                    messages.error(request, f"An account with email '{email}' already exists. Please log in.")
                    return redirect(redirect_err_url)

                site = SiteSetting.get_settings()
                require_otp = getattr(site, 'require_email_otp', True)

                # Check if email is already verified in this session
                is_verified = (request.session.get('checkout_verified_email') == email)

                # Check if user submitted an OTP with this form
                provided_otp = request.POST.get('checkout_otp', '').strip()
                if not is_verified and provided_otp:
                    v_ok, _ = OTPService.verify_otp(email, provided_otp, purpose=EmailOTP.Purpose.CHECKOUT)
                    if v_ok:
                        is_verified = True
                        request.session['checkout_verified_email'] = email
                        request.session.modified = True

                if require_otp and not is_verified:
                    # Save entire order in session and send OTP
                    request.session['pending_checkout_order'] = request.POST.dict()
                    request.session.modified = True

                    success, msg = OTPService.generate_and_send_otp(
                        email=email,
                        first_name=first_name,
                        purpose=EmailOTP.Purpose.CHECKOUT,
                        request=request
                    )
                    if not success:
                        messages.error(request, msg)
                        return redirect(redirect_err_url)

                    messages.info(request, f"A 6-digit verification code has been sent to {email}. Please enter it below to complete your order.")
                    return redirect('cart_verify_checkout_otp')

                with db_transaction.atomic():
                    new_user = User.objects.create_user(
                        email=email,
                        first_name=first_name,
                        last_name=last_name or 'Client',
                        password=password,
                        role=User.Role.CLIENT,
                    )
                    ClientProfile.objects.update_or_create(
                        user=new_user,
                        defaults={
                            'phone': phone,
                            'company_name': company,
                            'country': 'BD',
                            'is_email_verified': True,
                        }
                    )
                    login(request, new_user, backend='django.contrib.auth.backends.ModelBackend')
                    current_user = new_user


        # 2. Compute Prices
        hosting_amount = Decimal('0.00')
        if package:
            m_price = package.sell_monthly_price or Decimal('0.00')
            a_price = package.sell_annual_price or (m_price * 10 if m_price > 0 else Decimal('0.00'))

            if m_price <= 0 and billing_cycle in ('monthly', 'quarterly', 'semi_annual'):
                billing_cycle = 'annual'

            if billing_cycle == 'monthly' and m_price > 0:
                hosting_amount = m_price
            elif billing_cycle == 'quarterly' and package.sell_quarterly_price:
                hosting_amount = package.sell_quarterly_price
            elif billing_cycle == 'semi_annual' and package.sell_semi_annual_price:
                hosting_amount = package.sell_semi_annual_price
            elif billing_cycle == 'biennial':
                hosting_amount = package.apply_markup(getattr(package, 'biennial_price', None)) or (a_price * Decimal('1.80'))
            elif billing_cycle == 'triennial':
                hosting_amount = package.apply_markup(getattr(package, 'triennial_price', None)) or (a_price * Decimal('2.50'))
            else:
                billing_cycle = 'annual'
                hosting_amount = a_price

        domain_amount = Decimal('0.00')
        clean_domain = domain.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0] if domain else ''
        
        if is_domain_only or domain_option in ('register', 'transfer'):
            _, ext = DomainService.extract_tld(clean_domain)
            tld_obj = get_cached_tld_pricing_for(ext)
            if domain_option == 'transfer':
                domain_amount = tld_obj.transfer_price if tld_obj else Decimal('1350.00')
            else:
                domain_amount = tld_obj.register_price if tld_obj else Decimal('1350.00')

        total_amount = hosting_amount + domain_amount

        # 3. Create Pending Hosting Account & Domain Records in Atomic Transaction
        with db_transaction.atomic():
            account = None
            if package and clean_domain:
                cpanel_user = ProvisioningService.generate_cpanel_username(clean_domain)
                cpanel_pass = ProvisioningService.generate_secure_password()

                days_map = {
                    'monthly': 30,
                    'quarterly': 90,
                    'semi_annual': 180,
                    'annual': 365,
                    'biennial': 730,
                    'triennial': 1095,
                }
                next_due = timezone.now().date() + timezone.timedelta(days=days_map.get(billing_cycle, 365))

                account = HostingAccount.objects.filter(domain=clean_domain).first()
                if account:
                    if account.status == HostingAccount.Status.ACTIVE:
                        messages.error(request, f"A hosting account for domain '{clean_domain}' is already active.")
                        return redirect(redirect_err_url)
                    account.user = current_user
                    account.package = package
                    account.server = package.server
                    account.status = HostingAccount.Status.PENDING
                    account.billing_cycle = billing_cycle
                    account.amount = hosting_amount
                    account.next_due_date = next_due
                    account.set_account_password(cpanel_pass)
                    account.save()
                else:
                    account = HostingAccount.objects.create(
                        user=current_user,
                        package=package,
                        server=package.server,
                        domain=clean_domain,
                        username=cpanel_user,
                        status=HostingAccount.Status.PENDING,
                        billing_cycle=billing_cycle,
                        amount=hosting_amount,
                        next_due_date=next_due,
                    )
                    account.set_account_password(cpanel_pass)
                    account.save()

            # Domain record if new registration or transfer or domain-only
            domain_record = None
            if (is_domain_only or domain_option in ('register', 'transfer')) and clean_domain:
                _, ext = DomainService.extract_tld(clean_domain)
                tld_obj = get_cached_tld_pricing_for(ext)
                registrar = tld_obj.registrar if (tld_obj and tld_obj.registrar) else DomainRegistrar.objects.filter(is_default=True).first()

                domain_record = Domain.objects.filter(domain_name=clean_domain).first()
                if domain_record:
                    domain_record.user = current_user
                    domain_record.registrar = registrar
                    domain_record.status = Domain.Status.PENDING
                    domain_record.nameserver_1 = ns1 or 'srv1.whitednszone.com'
                    domain_record.nameserver_2 = ns2 or 'srv2.whitednszone.com'
                    domain_record.nameserver_3 = ns3
                    domain_record.nameserver_4 = ns4
                    domain_record.nameserver_5 = ns5
                    domain_record.dns_management = bool(dns_mgmt)
                    domain_record.email_forwarding = bool(email_fwd)
                    domain_record.id_protection = bool(id_prot)
                    domain_record.nexus_category = nexus_cat
                    domain_record.nexus_country = nexus_country
                    domain_record.nexus_purpose = nexus_purpose
                    domain_record.save()
                else:
                    domain_record = Domain.objects.create(
                        user=current_user,
                        registrar=registrar,
                        domain_name=clean_domain,
                        registration_years=1,
                        status=Domain.Status.PENDING,
                        registration_date=timezone.now().date(),
                        expiry_date=timezone.now().date() + timezone.timedelta(days=365),
                        next_due_date=timezone.now().date() + timezone.timedelta(days=365),
                        nameserver_1=ns1 or 'srv1.whitednszone.com',
                        nameserver_2=ns2 or 'srv2.whitednszone.com',
                        nameserver_3=ns3,
                        nameserver_4=ns4,
                        nameserver_5=ns5,
                        dns_management=bool(dns_mgmt),
                        email_forwarding=bool(email_fwd),
                        id_protection=bool(id_prot),
                        nexus_category=nexus_cat,
                        nexus_country=nexus_country,
                        nexus_purpose=nexus_purpose,
                        auto_renew=True,
                    )

            # Check for promo coupon
            coupon_code = cart.get('coupon_code')
            applied_coupon = None
            discount_amount = Decimal('0.00')
            if coupon_code:
                coupon_obj = Coupon.objects.filter(code__iexact=coupon_code, is_active=True).first()
                if coupon_obj:
                    is_valid, _ = coupon_obj.is_valid_for_cart(total_amount, user=current_user)
                    if is_valid:
                        applied_coupon = coupon_obj
                        discount_amount = coupon_obj.calculate_discount(total_amount)

            # 4. Create Unpaid Invoice with line items
            inv_number = InvoiceNumberGenerator.generate()
            inv_type = Invoice.InvoiceType.DOMAIN if is_domain_only else Invoice.InvoiceType.HOSTING
            invoice_final_total = max(Decimal('0.00'), total_amount - discount_amount)
            
            invoice = Invoice.objects.create(
                invoice_number=inv_number,
                user=current_user,
                invoice_type=inv_type,
                hosting_account=account,
                domain=domain_record,
                coupon=applied_coupon,
                discount_amount=discount_amount,
                status=Invoice.Status.UNPAID,
                subtotal=total_amount,
                total=invoice_final_total,
                issued_date=timezone.now().date(),
                due_date=timezone.now().date() + timezone.timedelta(days=7),
            )

            if applied_coupon:
                CouponUsage.objects.create(
                    coupon=applied_coupon,
                    user=current_user,
                    invoice=invoice,
                    discount_amount=discount_amount,
                )
                applied_coupon.used_count += 1
                applied_coupon.save(update_fields=['used_count'])

            # Hosting Line Item (if hosting purchased)
            if package and hosting_amount > 0:
                loc_label = {'germany': 'Germany', 'finland': 'Finland', 'bdix': 'BDIX BD'}.get(request.POST.get('server_location', 'germany').lower(), 'Germany')
                InvoiceItem.objects.create(
                    invoice=invoice,
                    description=f"Web Hosting - {package.name} ({clean_domain}) [{billing_cycle.title()}] - Server: {loc_label}",
                    quantity=Decimal('1.00'),
                    unit_price=hosting_amount,
                    line_total=hosting_amount,
                )

            # Domain Line Item (if applicable)
            if (is_domain_only or domain_option in ('register', 'transfer')) and domain_amount > 0:
                action_text = "Domain Transfer" if domain_option == 'transfer' else "Domain Registration"
                InvoiceItem.objects.create(
                    invoice=invoice,
                    description=f"{action_text} - {clean_domain} (1 Year)",
                    quantity=Decimal('1.00'),
                    unit_price=domain_amount,
                    line_total=domain_amount,
                )

            # Record manual payment transaction if submitted on checkout
            if trx_id:
                Transaction.objects.create(
                    invoice=invoice,
                    user=current_user,
                    gateway=gateway_choice if gateway_choice in dict(Gateway.choices) else Gateway.DIRECT_CRYPTO,
                    status=Transaction.Status.PENDING,
                    gateway_transaction_id=trx_id,
                    amount=invoice.total,
                    gateway_response={
                        'sender_number': sender_number,
                        'notes': notes,
                        'submitted_at': timezone.now().isoformat(),
                        'channel': 'cart_checkout_direct',
                    }
                )

        # ── AUTO-REDIRECT TO ONLINE PAYMENT GATEWAYS ──
        # Clear cart from session upon order completion
        clear_cart_session(request)

        if gateway_choice in ('webkoders', 'online'):
            try:
                from billing.gateway_factory import get_payment_gateway
                from core.models import SiteSetting
                site_set = SiteSetting.get_settings()
                gateway_obj = get_payment_gateway('webkoders')
                callback_url = getattr(site_set, 'webkoders_webhook_url', None) or request.build_absolute_uri('/payments/webhook/')
                return_url = request.build_absolute_uri(f'/payments/complete/?order_id={invoice.id}')
                res = gateway_obj.initiate_payment(
                    invoice=invoice,
                    customer=current_user,
                    callback_url=callback_url,
                    return_url=return_url,
                )
                if res and res.get('payment_url'):
                    return redirect(res['payment_url'])
            except Exception as exc:
                logger.warning("WebKoders initiation notice: %s", exc)
                messages.warning(
                    request,
                    f"Invoice #{invoice.invoice_number} created. Online payment gateway notice: {exc!s}. You can pay directly from your client dashboard."
                )
                return redirect(f"/dashboard/?tab=invoices&pay_invoice={invoice.id}")

        if trx_id:
            messages.success(
                request,
                f"Order placed successfully! Invoice #{invoice.invoice_number} (৳{invoice.total} BDT) recorded with Payment TrxID: '{trx_id}'. "
                f"Your order will be automatically activated as soon as the payment is verified by our team."
            )
            return redirect('/dashboard/?tab=invoices')
        else:
            messages.success(
                request,
                f"Order placed successfully! Invoice #{invoice.invoice_number} (৳{invoice.total} BDT) has been created. "
                f"Please submit your payment details to activate your order."
            )
            return redirect(f"/dashboard/?tab=invoices&pay_invoice={invoice.id}")

    except Exception as exc:
        logger.exception("Error processing cart complete order: %s", exc)
        messages.error(request, f"Error processing order: {exc!s}")
        return redirect(redirect_err_url)


# ─── AJAX PROMO CODE / COUPON HANDLERS ────────────────────────────────────────

@require_http_methods(["POST"])
def cart_apply_coupon_view(request):
    """AJAX endpoint to validate and apply promo discount voucher."""
    code = request.POST.get('coupon_code', '').strip().upper()
    subtotal_val = request.POST.get('subtotal', '0.00')
    try:
        subtotal = Decimal(str(subtotal_val))
    except Exception:
        subtotal = Decimal('0.00')

    if not code:
        return JsonResponse({'success': False, 'message': 'Please enter a promo code.'})

    coupon = Coupon.objects.filter(code__iexact=code, is_active=True).first()
    if not coupon:
        return JsonResponse({'success': False, 'message': f"Promo code '{code}' is invalid or does not exist."})

    is_valid, err_msg = coupon.is_valid_for_cart(subtotal, user=request.user)
    if not is_valid:
        return JsonResponse({'success': False, 'message': err_msg})

    discount = coupon.calculate_discount(subtotal)
    new_total = max(Decimal('0.00'), subtotal - discount)

    cart = get_cart_session(request)
    cart['coupon_code'] = coupon.code
    update_cart_session(request, **cart)

    return JsonResponse({
        'success': True,
        'code': coupon.code,
        'discount_type': coupon.discount_type,
        'discount_value': str(coupon.discount_value),
        'discount_amount': f"{discount:.2f}",
        'new_total': f"{new_total:.2f}",
        'message': f"Promo code '{coupon.code}' applied successfully!"
    })


@require_http_methods(["POST"])
def cart_remove_coupon_view(request):
    """AJAX endpoint to remove applied promo code from cart."""
    cart = get_cart_session(request)
    cart['coupon_code'] = None
    update_cart_session(request, **cart)
    return JsonResponse({'success': True, 'message': 'Promo code removed.'})
