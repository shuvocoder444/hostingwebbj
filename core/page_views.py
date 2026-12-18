"""
Marketing & Product Specific Dedicated Page Views
===================================================
Handles dedicated landing pages for:
- Company: About Us, Contact Us, Our Datacenter, Blog
- Domains: Register Domain, Transfer Domain
- Hosting: Singapore NVMe, USA Super-Fast, BDIX Server, Premium Business, Turbo Cloud, Reseller, VPS
"""
from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMessage
from django.shortcuts import render

from core.views import get_cached_tld_prices, get_packages_for_page


def about_us_view(request):
    """About Us & Company Overview Page."""
    return render(request, 'pages/about_us.html', {
        'page_title': 'About Us',
    })


def contact_us_view(request):
    """Contact Us & Technical Support Desk Page."""
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip()
        subject = request.POST.get('subject', '').strip()
        message_text = request.POST.get('message', '').strip()
        
        if name and email and message_text:
            try:
                from core.models import SiteSetting
                site_settings = SiteSetting.objects.first()
                support_email = site_settings.support_email if site_settings and site_settings.support_email else 'support@velohoster.com'
                EmailMessage(
                    subject=f"VeloHoster website inquiry: {subject or 'General inquiry'}",
                    body=f"From: {name} <{email}>\n\n{message_text}",
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[support_email],
                    reply_to=[email],
                ).send(fail_silently=False)
                messages.success(request, f"Thanks, {name}. Your message has been sent to our support team.")
            except Exception:
                messages.error(request, "We could not send your message right now. Please email the support address shown on this page.")
        else:
            messages.error(request, "Please fill in all required fields.")
            
    return render(request, 'pages/contact_us.html', {
        'page_title': 'Contact Us',
    })


def our_datacenter_view(request):
    """Datacenter Locations, Network Specs, and Speed Test Pings Page."""
    return render(request, 'pages/our_datacenter.html', {
        'page_title': 'Hosting Locations',
    })


def blog_view(request):
    """Hosting Knowledge Base, Tutorials & Tech Articles."""
    return render(request, 'pages/blog.html', {
        'page_title': 'Resources',
    })


def domain_register_view(request):
    """Dedicated Domain Registration & Search Portal."""
    return render(request, 'pages/domain_register.html', {
        'page_title': 'Domain Registration & Pricing',
        'tld_prices': get_cached_tld_prices(),
    })


def domain_transfer_view(request):
    """Domain Transfer to VeloHoster with 1 Year Extension."""
    return render(request, 'pages/domain_transfer.html', {
        'page_title': 'Domain Transfers',
        'tld_prices': get_cached_tld_prices(),
    })


def hosting_singapore_view(request):
    """Singapore NVMe SSD High Performance Web Hosting."""
    return render(request, 'pages/hosting_singapore.html', {
        'page_title': 'Singapore Web Hosting',
        'packages': get_packages_for_page('singapore'),
        'location': 'Singapore 🇸🇬',
    })


def hosting_usa_view(request):
    """USA NVMe SSD Super Fast Web Hosting."""
    return render(request, 'pages/hosting_usa.html', {
        'page_title': 'USA Web Hosting',
        'packages': get_packages_for_page('usa'),
        'location': 'USA 🇺🇸',
    })


def hosting_germany_view(request):
    """Germany Frankfurt Datacenter High-Speed Web Hosting."""
    return render(request, 'pages/hosting_germany.html', {
        'page_title': 'Germany Web Hosting',
        'packages': get_packages_for_page('germany'),
        'location': 'Frankfurt, Germany 🇩🇪',
    })


def hosting_finland_view(request):
    """Finland Helsinki Nordic Cloud Infrastructure Web Hosting."""
    return render(request, 'pages/hosting_finland.html', {
        'page_title': 'Finland Web Hosting',
        'packages': get_packages_for_page('finland'),
        'location': 'Helsinki, Finland 🇫🇮',
    })


def hosting_bdix_view(request):
    """Premium BDIX 10Gbps Bangladeshi Server Hosting."""
    return render(request, 'pages/hosting_bdix.html', {
        'page_title': 'BDIX Web Hosting in Bangladesh',
        'packages': get_packages_for_page('bdix'),
        'location': 'Dhaka BDIX 🇧🇩',
    })


def hosting_premium_view(request):
    """Premium Hosting for Business & High-Traffic Corporate Websites."""
    return render(request, 'pages/hosting_premium.html', {
        'page_title': 'Business Web Hosting',
        'packages': get_packages_for_page('premium'),
    })


def hosting_turbo_cloud_view(request):
    """Turbo Cloud Hosting Optimized for WooCommerce & E-Commerce."""
    return render(request, 'pages/hosting_turbo_cloud.html', {
        'page_title': 'E-commerce Hosting',
        'packages': get_packages_for_page('turbo'),
    })


def hosting_reseller_view(request):
    """Cheap & Powerful White-Label cPanel/WHM Reseller Hosting."""
    return render(request, 'pages/hosting_reseller.html', {
        'page_title': 'Reseller Web Hosting',
        'packages': get_packages_for_page('reseller'),
    })


_VPS_FILTER_RULES = {
    'bdix-nvme': {
        'title': 'BDIX NVMe KVM VPS (Intel Xeon)',
        'include': ('bdix nvme vps',),
        'exclude': ('platinum', 'rdp'),
    },
    'platinum': {
        'title': 'BDIX NVMe KVM VPS (Intel Platinum)',
        'include': ('bdix nvme platinum vps',),
        'exclude': ('rdp',),
    },
    'bdix-vps': {
        'title': 'BDIX Managed VPS',
        'include': ('bdix vps', 'bdix linux'),
        'exclude': ('nvme', 'rdp', 'platinum'),
    },
    'bdix-rdp': {
        'title': 'BDIX NVMe Windows RDP VPS',
        'include': ('bdix rdp', 'bdix nvme rdp'),
        'exclude': ('platinum',),
    },
    'platinum-rdp': {
        'title': 'BDIX Platinum Windows RDP VPS',
        'include': ('bdix nvme platinum rdp',),
        'exclude': (),
    },
    'backup': {
        'title': 'BDIX Backup / Storage Server',
        'include': ('backup server',),
        'exclude': (),
    },
    'usa-kvm': {
        'title': 'AMD EPYC KVM VPS (USA)',
        'include': ('usa amd epyc kvm',),
        'exclude': ('rdp',),
    },
    'usa-rdp': {
        'title': 'USA AMD EPYC Windows RDP VPS',
        'include': ('usa amd epyc kvm rdp', 'usa amd epyc rdp'),
        'exclude': (),
    },
    'uk': {
        'title': 'UK AMD EPYC KVM VPS',
        'include': ('uk amd epyc',),
        'exclude': (),
    },
    'nl': {
        'title': 'Netherlands AMD EPYC KVM VPS',
        'include': ('netherlands amd epyc',),
        'exclude': (),
    },
}


def hosting_vps_view(request):
    """Managed Cloud KVM VPS Hosting."""
    packages = get_packages_for_page('vps')
    filter_key = (request.GET.get('filter') or '').strip().lower()
    rule = _VPS_FILTER_RULES.get(filter_key)
    page_title = 'Cloud VPS Hosting'
    if rule:
        page_title = rule['title']
        inc = rule['include']
        exc = rule['exclude']
        seen_names = set()
        deduped = []
        for p in packages:
            nl = p.name.lower()
            if any(kw in nl for kw in inc) and not any(ex in nl for ex in exc):
                clean_key = nl.split('(#')[0].strip()
                if clean_key not in seen_names:
                    seen_names.add(clean_key)
                    deduped.append(p)
        packages = deduped
    return render(request, 'pages/hosting_vps.html', {
        'page_title': page_title,
        'packages': packages,
        'active_filter': filter_key,
    })


def terms_of_service_view(request):
    """Terms of Service & Acceptable Use Policy (AUP) Page."""
    return render(request, 'pages/terms_of_service.html', {
        'page_title': 'Terms of Service & Acceptable Use Policy — VeloHoster',
    })
