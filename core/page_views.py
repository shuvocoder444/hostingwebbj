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


from django.http import Http404

_VPS_FILTER_RULES = {
    'bdix-nvme': {
        'title': 'BDIX NVMe KVM VPS (Intel Xeon)',
        'badge': 'BDIX NVMe KVM',
        'subtitle': 'Fastest local NVMe KVM virtual servers in Bangladesh with 1–10 Gbps BDIX peering and 1 Free Dedicated IPv4.',
        'include': ('bdix nvme vps',),
        'exclude': ('platinum', 'rdp'),
    },
    'bdix-platinum': {
        'title': 'BDIX NVMe KVM VPS (Platinum)',
        'badge': 'Intel Xeon Platinum',
        'subtitle': 'Enterprise Intel Xeon Platinum NVMe KVM instances for demanding databases, high-traffic stores, and SaaS.',
        'include': ('bdix nvme platinum vps',),
        'exclude': ('rdp',),
    },
    'bdix-managed': {
        'title': 'BDIX Managed VPS',
        'badge': 'Managed BDIX VPS',
        'subtitle': 'Fully managed Bangladesh KVM virtual servers — we handle setup, hardening, monitoring, and updates.',
        'include': ('bdix vps', 'bdix linux'),
        'exclude': ('nvme', 'rdp', 'platinum'),
    },
    'bdix-rdp': {
        'title': 'BDIX NVMe Windows RDP VPS',
        'badge': 'BDIX Windows RDP',
        'subtitle': 'Low-latency Windows Server 2022 / 2019 Remote Desktop VPS on pure NVMe storage in Bangladesh.',
        'include': ('bdix rdp', 'bdix nvme rdp'),
        'exclude': ('platinum',),
    },
    'bdix-platinum-rdp': {
        'title': 'BDIX Platinum Windows RDP',
        'badge': 'Platinum Windows RDP',
        'subtitle': 'High-frequency Intel Xeon Platinum Windows RDP servers with dedicated Administrator access.',
        'include': ('bdix nvme platinum rdp',),
        'exclude': (),
    },
    'bdix-backup': {
        'title': 'BDIX Backup / Storage Server',
        'badge': 'BDIX Storage & Backup',
        'subtitle': 'High-capacity 500 GB to 15 TB BDIX backup & archive servers with SFTP, Rsync, and SSH access.',
        'include': ('backup server',),
        'exclude': (),
    },
    'usa-kvm': {
        'title': 'AMD EPYC KVM VPS (USA)',
        'badge': 'USA AMD EPYC KVM',
        'subtitle': 'High-clock AMD EPYC NVMe KVM servers hosted in the United States with global low-latency transit.',
        'include': ('usa amd epyc kvm',),
        'exclude': ('rdp',),
    },
    'usa-rdp': {
        'title': 'USA AMD EPYC Windows RDP',
        'badge': 'USA Windows RDP',
        'subtitle': 'United States AMD EPYC Windows Server Remote Desktop VPS with full Administrator control.',
        'include': ('usa amd epyc kvm rdp', 'usa amd epyc rdp'),
        'exclude': (),
    },
    'uk-kvm': {
        'title': 'UK AMD EPYC KVM VPS',
        'badge': 'United Kingdom KVM',
        'subtitle': 'AMD EPYC NVMe KVM virtual servers in Coventry, United Kingdom for UK & European audiences.',
        'include': ('uk amd epyc',),
        'exclude': (),
    },
    'netherlands-kvm': {
        'title': 'Netherlands AMD EPYC KVM',
        'badge': 'Netherlands KVM',
        'subtitle': 'Privacy-focused AMD EPYC NVMe KVM servers in Amsterdam, Netherlands with Tier-1 EU routing.',
        'include': ('netherlands amd epyc',),
        'exclude': (),
    },
}

# Legacy query-param aliases -> canonical category slug
_VPS_FILTER_ALIASES = {
    'platinum': 'bdix-platinum',
    'bdix-vps': 'bdix-managed',
    'platinum-rdp': 'bdix-platinum-rdp',
    'backup': 'bdix-backup',
    'uk': 'uk-kvm',
    'nl': 'netherlands-kvm',
}


def _render_vps_page(request, filter_key: str):
    packages = get_packages_for_page('vps')
    canonical_key = _VPS_FILTER_ALIASES.get(filter_key, filter_key)
    rule = _VPS_FILTER_RULES.get(canonical_key)
    page_title = 'Cloud VPS Hosting'
    hero_badge = 'VPS plans'
    hero_subtitle = 'Compare available VPS plans and review their listed resources, operating system options, access and management terms.'
    if rule:
        page_title = rule['title']
        hero_badge = rule['badge']
        hero_subtitle = rule['subtitle']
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
        'hero_badge': hero_badge,
        'hero_subtitle': hero_subtitle,
        'packages': packages,
        'active_filter': canonical_key,
    })


def hosting_vps_view(request):
    """Managed Cloud KVM VPS Hosting (all plans or ?filter=...)."""
    filter_key = (request.GET.get('filter') or '').strip().lower()
    return _render_vps_page(request, filter_key)


def hosting_vps_category_view(request, category_slug):
    """Dedicated page for each VPS/RDP/Backup sub-menu category."""
    slug = (category_slug or '').strip().lower()
    canonical = _VPS_FILTER_ALIASES.get(slug, slug)
    if canonical not in _VPS_FILTER_RULES:
        raise Http404("VPS category not found.")
    return _render_vps_page(request, canonical)


def terms_of_service_view(request):
    """Terms of Service & Acceptable Use Policy (AUP) Page."""
    return render(request, 'pages/terms_of_service.html', {
        'page_title': 'Terms of Service & Acceptable Use Policy — VeloHoster',
    })
