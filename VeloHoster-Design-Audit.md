# VeloHoster design and authenticity audit

**Status:** Audit complete; first refinement pass implemented in the local workspace. Changes are not deployed.

## Scope and limits

The repository is a Django site and customer portal. This review covers route definitions, shared navigation and styles, the homepage, domain and hosting pages, account and checkout templates, dashboard/service views, and support/company pages. The homepage and product pages are server-rendered from Django templates; cart, account, billing, provisioning, registrar, and support behavior is distributed across Django apps and integrations.

The supplied public URL could not be loaded by the available browser tool. No browser session, production account, payment transaction, registrar transaction, or server provisioning check was available. Findings below are therefore grounded in source inspection. A live visual audit and verification of claims against current business/vendor records remain outstanding; they must precede work on related pages or copy.

## Findings by area

### Public site and navigation

- `templates/base.html` supplies a large shared header with nested desktop hover menus and a separate mobile menu. Labels and helper text include hard-coded latency, DDoS, green-energy, and availability-style claims that need evidence and may drift from product configuration.
- Shared header, toast, and page elements use many rounded containers, shadows, icon badges, and hover effects. The homepage adds multiple gradients, glowing blur shapes, animated status indicators, and gradient calls to action. Across pages this produces a familiar template-heavy SaaS appearance rather than a distinctive hierarchy.
- The shared page title and metadata defaults contain broad promotional language. In `base.html`, the homepage JSON-LD block appears to have a trailing comma after the `WebSite` description before `publisher`; validate the generated structured data before changing SEO output.
- Navigation, footer, and mobile menu need a route-by-route and keyboard/touch review. Source inspection alone cannot establish the visual behavior at real viewport sizes.

### Homepage and marketing pages

- `templates/index.html` is a very long, multi-purpose landing page: hosting category tabs and pricing, domain lookup/bulk/AI flows, transfer search, infrastructure feature blocks, OS content, and many calls to action. The number of modules and repeated panel treatments compete for attention.
- Content includes absolute or unverified statements such as “100% Reliable,” “100% Live Availability,” “Enterprise,” and performance/location claims. These should be tied to verifiable package or provider data, qualified, or removed. Product specifications should remain data-driven where already available.
- `templates/pages/hosting_*.html` repeats the same broad “fast/premium/ultra” sales vocabulary and uses location-specific gradients and badges. Some page metadata contains awkward keyword stuffing (for example, misspellings in the Finland/Germany descriptions). Claims about renewable energy, GDPR, network capacity, latency, CPU, and server tiers require source confirmation.
- `templates/pages/about_us.html`, `our_datacenter.html`, and `blog.html` contain company and infrastructure storytelling. The source does not establish that facility imagery, maps, uptime indicators, stats, or article cards are current, owned, or substantiated. Avoid replacing these with stock “company” imagery; first establish which assets and facts are authentic.
- At audit time, `core/page_views.py` displayed a received message without delivering it. The first implementation pass now attempts delivery to the configured support email and reports a send failure honestly; actual SMTP delivery still needs staging verification.

### Domain and order journey

- The repository has routes and templates for domain registration/transfer, cart domain choice, configuration, OTP verification, checkout, coupons, and payment. This is a multi-step transactional flow and should be treated as a high-risk area for visual changes.
- Checkout includes several payment methods, account registration/login modes, OTP actions, and copy/network controls. The current source suggests significant inline JavaScript and dense option panels. Verify every gateway and state transition with safe test credentials before modifying the flow.
- `templates/dashboard.html` includes a domain-order modal posting to `/api/v1/domains/web/order/`; that literal route is not evident in the root URL configuration inspected. Confirm whether another include supplies it before touching the control.
- Hidden/conditional states, validation, errors, and mobile behavior cannot be confirmed from static inspection. Preserve form names, POST targets, CSRF handling, query parameters, and gateway payloads during future refinements.

### Client portal and service management

- `templates/dashboard.html` is a large single-page-like template with sidebar tabs, summary tiles, modals, bottom navigation, billing, domains, profile, and service controls. The interface is card-heavy and icon-dense; interactive non-semantic clickable `<div>` elements also appear in summary navigation and deserve keyboard/accessibility review.
- `core/views.py` constructs dashboard/service data. In `service_detail_view`, analytics includes fixed request counts, country/IP/request lists, and fallback bandwidth values. These are presented as customer analytics despite not being live account data in the inspected code. Remove or clearly label these values before claiming to show customer traffic.
- The same view makes live service and cPanel calls for certain tabs. The account UI must distinguish loaded, unavailable, stale, and empty data without suggesting a successful live lookup when a provider call failed.
- `service_hpanel_action_view` includes VPS power and reinstall branches that display success messages but the inspected branches do not invoke a VPS provider operation. The cancellation view logs a request and displays a success message without persisting a request in the shown implementation. These are priority functional/trust defects; do not polish the success presentation until backend behavior is confirmed and corrected by the product owner.
- Account, hosting, domain, invoice, and support screens should share the brand palette and type scale while retaining task-specific layouts. A single marketing-style card system should not be imposed on operational tables and forms.

### Authentication, billing, support, and feedback

- Login, registration, and OTP are separate templates in the same base layout. Review error visibility, field retention, password controls, focus states, and mobile keyboard behavior without changing authentication semantics.
- Invoice payment and cart gateway behavior are implemented in Django views and gateway services; a source-only audit cannot establish successful external payment. Preserve provider callbacks, webhook verification, and URLs.
- Ticket list/create/detail templates provide actual support workflows. Avoid claiming a 24/7 response guarantee unless the service terms substantiate it. Review empty, error, closed, and pending states as well as the forms.
- Toasts in `base.html` can be dismissed, but their timing, screen-reader announcement, and persistence behavior need a browser review. Across the application, loading and provider-failure states need explicit review.

### Visual system and assets

- `static/css/input.css` sets Inter globally and defines brand helpers, while templates mostly use utility classes directly. The supplied direction (navy `#101B35`, blue `#3978F6`, white, and light gray) is not yet consistently expressed in the templates, which use several blues, indigos, purples, greens, and amber accents.
- Assets include SVG infrastructure illustrations, maps, cPanel imagery, banners, and files with generic or stock-like filenames. Filenames alone do not prove whether an image is authentic or licensed. Inventory provenance and actual rendered appearance before replacing or retaining assets.
- No project-level `AGENTS.md` was found in the listed source paths. The working tree was clean at audit start.

## Prioritized improvement plan

### P0 — Establish truth and protect transactional behavior

1. Confirm with the business owner the authoritative package specs, locations, support hours, uptime/service commitments, and evidence for infrastructure and performance claims.
2. Trace remaining misleading-success paths: VPS power/reinstall controls and the domain-order modal endpoint. Contact email and cancellation ticket recording have been implemented locally; verify them in staging before release. Fixed customer analytics have been removed from the service view.
3. Capture the current cart, authentication, invoice payment, domain, provisioning, and support flows as regression baselines. Preserve routes, forms, gateway integrations, data, and feature behavior.

### P1 — Correct the shared foundation

1. Define a small token set for brand colors, typography, spacing, borders, focus, and status states using the existing Tailwind pipeline.
2. Simplify the shared header/footer and responsive navigation, improve keyboard semantics, and establish accessible form/button/toast states.
3. Validate metadata and JSON-LD output while preserving canonical URLs, titles, descriptions, and indexability intent.

### P2 — Refine public conversion pages

1. Recompose the homepage around the primary hosting/domain tasks, reducing duplicated promo panels and decorative effects.
2. Align hosting/location pages to a coherent information structure while varying composition where the product warrants it. Keep real package data and factual specifications.
3. Review company, data-center, and blog content for substantiation and asset provenance. Use owned/provider-approved infrastructure imagery or accurate product screenshots only.
4. Improve domain search results and order-step clarity, including loading, unavailable, validation, empty, and error states.

### P3 — Refine the client product

1. Give dashboard overview, service management, domains, billing, profile, and tickets clearer task-focused layouts with consistent controls and responsive tables.
2. Make operational data provenance and freshness clear; remove fixed sample metrics from customer-facing analytics unless explicitly identified as examples.
3. Refine login/registration/OTP, invoices, checkout, payment, and support screens after their functional baselines are established.

### P4 — Quality review

1. Review representative pages at desktop, tablet, and mobile widths; keyboard and screen-reader states; link and form targets; browser console; and asset loading.
2. Exercise checkout, authentication, payment sandbox callbacks, registrar flows, provisioning actions, dashboard actions, and tickets in a safe staging environment.
3. Compare public and portal visual language and resolve regressions before release.

## Recommended implementation order

Start with the P0 truth and behavior review, then the shared visual foundation (P1), followed by one representative public page and one client-portal page as pilot refinements. Proceed to the remaining routes only after those pilots retain behavior and establish the approved visual system. External provider behavior, business claim verification, and production browser checks require staging access and authoritative business information not present in this repository.

## Implementation pass completed

- Updated shared brand tokens, visible keyboard focus states, reduced-motion handling, navigation, footer, and the homepage layout and copy.
- Reworked About, Hosting Locations, Blog, and several hosting/location, domain, contact, order, service, dashboard, and ticket screens to use clearer, more restrained copy and page-specific structure.
- Removed or qualified unsupported uptime, refund, latency, traffic capacity, security, availability, and infrastructure claims in the reviewed templates. Plan-specific facts remain tied to package data where possible.
- Contact form now attempts delivery to the configured support email and reports a send failure truthfully. Cancellation now records a linked support ticket. VPS power/reinstall controls disclose that provider actions are not connected.
- Removed sample service analytics and fake server IP and usage data. Health UI distinguishes a limited check from a full security scan and handles unavailable responses.
- Rebuilt the generated stylesheet. Final automated checks are being run after the latest edits.

## Release status and known limits

The local implementation is ready for review, but it has not been published. The ignored deployment scripts accept unknown SSH host keys (`AutoAddPolicy`), and the workspace does not provide a verified host fingerprint or a trusted deployment path for the target. Running them would risk sending production credentials and files to an impersonated host. A live update therefore cannot be reported as complete from this environment.

No browser session against the production site or staging credentials were available. Email delivery, checkout/payment providers, registrar operations, provisioning, and browser-level responsive and accessibility behavior still require checks in their intended environments. The source changes preserve existing workflows where possible; those external flows have not been exercised here.
