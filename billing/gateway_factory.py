"""
Payment Gateway Integrations
==============================
Implements bKash and SSLCommerz payment gateways.

Architecture:
  - BasePaymentGateway defines the interface.
  - Each gateway handles: initiation, IPN verification, status check.
  - IPN signature verification is MANDATORY before recording any payment.
  - get_payment_gateway() factory selects at runtime.

Security:
  - IPN endpoints verify gateway signature before trusting any data.
  - Gateway credentials loaded from settings (env-backed).
  - All raw IPN data is stored in Transaction.gateway_response for audit.
"""

import hashlib
import hmac
import logging
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Optional

import requests
from django.conf import settings

from core.exceptions import PaymentGatewayError, InvalidIPNSignature
from billing.models import Invoice, Transaction

logger = logging.getLogger('billing')


# ─── Base Gateway ─────────────────────────────────────────────────────────────

class BasePaymentGateway(ABC):
    """Interface all payment gateways must implement."""

    @abstractmethod
    def initiate_payment(self, invoice: Invoice, customer, callback_url: str) -> dict:
        """
        Initiate a payment session.
        Returns dict with 'payment_url' key for client redirect.
        """
        ...

    @abstractmethod
    def verify_ipn(self, request_data: dict, request_headers: dict) -> bool:
        """
        Verify the IPN/webhook signature.
        Returns True if valid, raises InvalidIPNSignature otherwise.
        """
        ...

    @abstractmethod
    def get_payment_status(self, payment_id: str) -> dict:
        """Query gateway for current payment status."""
        ...


# ─── bKash Gateway ────────────────────────────────────────────────────────────

class BKashGateway(BasePaymentGateway):
    """
    bKash Tokenized Payment Gateway.
    Flow: grant token → create payment → redirect → execute → verify
    """

    BASE_URL: str = getattr(settings, 'BKASH_BASE_URL',
                            'https://tokenized.sandbox.bka.sh/v1.2.0-beta')

    def __init__(self):
        self.app_key = getattr(settings, 'BKASH_APP_KEY', '')
        self.app_secret = getattr(settings, 'BKASH_APP_SECRET', '')
        self.username = getattr(settings, 'BKASH_USERNAME', '')
        self.password = getattr(settings, 'BKASH_PASSWORD', '')

    def _get_access_token(self) -> str:
        """Obtain bKash access token, cached in Redis for 55 minutes."""
        from django.core.cache import cache
        cache_key = 'bkash:access_token'
        cached_token = cache.get(cache_key)
        if cached_token:
            return cached_token

        url = f"{self.BASE_URL}/tokenized/checkout/token/grant"
        headers = {
            'Content-Type': 'application/json',
            'username': self.username,
            'password': self.password,
        }
        payload = {'app_key': self.app_key, 'app_secret': self.app_secret}

        try:
            response = requests.post(url, json=payload, headers=headers, timeout=15)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"bKash token grant failed: {exc}")

        if 'id_token' not in data:
            raise PaymentGatewayError(
                f"bKash token grant error: {data.get('statusMessage', 'Unknown error')}"
            )

        token = data['id_token']
        cache.set(cache_key, token, timeout=3300)  # 55 min (tokens valid for 60 min)
        return token

    def _get_headers(self) -> dict:
        return {
            'Content-Type': 'application/json',
            'Authorization': self._get_access_token(),
            'X-APP-Key': self.app_key,
        }

    def initiate_payment(self, invoice: Invoice, customer, callback_url: str) -> dict:
        """Create a bKash payment and return the payment URL."""
        url = f"{self.BASE_URL}/tokenized/checkout/create"
        payload = {
            'mode': '0011',
            'payerReference': str(customer.id),
            'callbackURL': callback_url,
            'amount': str(invoice.total),
            'currency': 'BDT',
            'intent': 'sale',
            'merchantInvoiceNumber': invoice.invoice_number,
        }

        try:
            response = requests.post(url, json=payload, headers=self._get_headers(), timeout=20)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"bKash payment create failed: {exc}")

        if data.get('statusCode') != '0000':
            raise PaymentGatewayError(
                f"bKash create error: {data.get('statusMessage')}", detail=data
            )

        return {
            'payment_url': data['bkashURL'],
            'payment_id': data['paymentID'],
            'gateway': 'bkash',
        }

    def execute_payment(self, payment_id: str) -> dict:
        """Execute (capture) a bKash payment after customer approval."""
        url = f"{self.BASE_URL}/tokenized/checkout/execute"
        try:
            response = requests.post(
                url, json={'paymentID': payment_id},
                headers=self._get_headers(), timeout=20,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"bKash execute failed: {exc}")

    def verify_ipn(self, request_data: dict, request_headers: dict) -> bool:
        """Verify by calling bKash query API — we never trust redirect params alone."""
        payment_id = request_data.get('paymentID')
        if not payment_id:
            raise InvalidIPNSignature("bKash callback missing paymentID")

        status_data = self.get_payment_status(payment_id)
        if status_data.get('transactionStatus') != 'Completed':
            raise InvalidIPNSignature(
                f"bKash payment not completed: {status_data.get('transactionStatus')}",
                detail=status_data
            )
        return True

    def get_payment_status(self, payment_id: str) -> dict:
        """Query bKash payment status."""
        url = f"{self.BASE_URL}/tokenized/checkout/payment/status"
        try:
            response = requests.post(
                url, json={'paymentID': payment_id},
                headers=self._get_headers(), timeout=15,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"bKash query failed: {exc}")


# ─── SSLCommerz Gateway ───────────────────────────────────────────────────────

class SSLCommerzGateway(BasePaymentGateway):
    """
    SSLCommerz Payment Gateway.
    IPN verified via SSLCommerz server-to-server validation API.
    """

    def __init__(self):
        self.store_id = getattr(settings, 'SSLCOMMERZ_STORE_ID', '')
        self.store_pass = getattr(settings, 'SSLCOMMERZ_STORE_PASS', '')
        is_sandbox = getattr(settings, 'SSLCOMMERZ_SANDBOX', True)
        self.base_url = (
            'https://sandbox.sslcommerz.com'
            if is_sandbox
            else 'https://securepay.sslcommerz.com'
        )

    def initiate_payment(self, invoice: Invoice, customer, callback_url: str) -> dict:
        """Initiate SSLCommerz session and return payment URL."""
        url = f"{self.base_url}/gwprocess/v4/api.php"
        payload = {
            'store_id': self.store_id,
            'store_passwd': self.store_pass,
            'total_amount': str(invoice.total),
            'currency': 'BDT',
            'tran_id': invoice.invoice_number,
            'success_url': callback_url,
            'fail_url': callback_url,
            'cancel_url': callback_url,
            'ipn_url': callback_url,
            'cus_name': customer.get_full_name(),
            'cus_email': customer.email,
            'cus_phone': getattr(getattr(customer, 'profile', None), 'phone', ''),
            'cus_add1': 'Dhaka',
            'cus_city': 'Dhaka',
            'cus_country': 'Bangladesh',
            'shipping_method': 'NO',
            'product_name': f'Invoice {invoice.invoice_number}',
            'product_category': 'Hosting',
            'product_profile': 'non-physical-goods',
        }

        try:
            response = requests.post(url, data=payload, timeout=20)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"SSLCommerz session create failed: {exc}")

        if data.get('status') != 'SUCCESS':
            raise PaymentGatewayError(
                f"SSLCommerz init error: {data.get('failedreason')}", detail=data
            )

        return {
            'payment_url': data['GatewayPageURL'],
            'session_key': data['sessionkey'],
            'gateway': 'sslcommerz',
        }

    def verify_ipn(self, request_data: dict, request_headers: dict) -> bool:
        """
        Verify SSLCommerz IPN via server-to-server validation API.
        Never trust the IPN data alone — always call the validation endpoint.
        """
        val_id = request_data.get('val_id')
        if not val_id:
            raise InvalidIPNSignature("SSLCommerz IPN missing val_id")

        url = f"{self.base_url}/validator/api/validationserverAPI.php"
        params = {
            'val_id': val_id,
            'store_id': self.store_id,
            'store_passwd': self.store_pass,
            'format': 'json',
        }

        try:
            response = requests.get(url, params=params, timeout=15)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"SSLCommerz validation failed: {exc}")

        if data.get('status') not in ('VALID', 'VALIDATED'):
            raise InvalidIPNSignature(
                f"SSLCommerz IPN validation failed: status={data.get('status')}",
                detail=data
            )
        return True

    def get_payment_status(self, payment_id: str) -> dict:
        url = f"{self.base_url}/validator/api/validationserverAPI.php"
        params = {
            'val_id': payment_id,
            'store_id': self.store_id,
            'store_passwd': self.store_pass,
            'format': 'json',
        }
        try:
            response = requests.get(url, params=params, timeout=15)
            return response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"SSLCommerz status check failed: {exc}")


# ─── Cryptomus Gateway ────────────────────────────────────────────────────────

class CryptomusGateway(BasePaymentGateway):
    """
    Cryptomus Payment Gateway (Crypto USDT/BTC/ETH + Global Cards & Apple Pay).
    Official API: https://doc.cryptomus.com/business/payments/creating-invoice
    """
    BASE_URL: str = 'https://api.cryptomus.com/v1'

    def __init__(self):
        from core.models import SiteSetting
        setting = SiteSetting.get_settings()
        self.merchant_id = getattr(setting, 'cryptomus_merchant_id', '') or getattr(settings, 'CRYPTOMUS_MERCHANT_ID', '')
        self.payment_api_key = getattr(setting, 'cryptomus_payment_api_key', '') or getattr(settings, 'CRYPTOMUS_PAYMENT_API_KEY', '')

    def _generate_sign(self, data: dict) -> str:
        import base64
        import hashlib
        import json
        data_json = json.dumps(data, separators=(',', ':'))
        encoded = base64.b64encode(data_json.encode('utf-8')).decode('utf-8')
        return hashlib.md5((encoded + self.payment_api_key).encode('utf-8')).hexdigest()

    def initiate_payment(self, invoice: Invoice, customer, callback_url: str) -> dict:
        if not self.merchant_id or not self.payment_api_key:
            raise PaymentGatewayError("Cryptomus Merchant ID or Payment API Key is not configured in Admin Settings.")

        # Convert BDT to USD using live exchange rate from settings
        from core.currency import get_exchange_rate
        rate = float(get_exchange_rate())
        amount_usd = round(float(invoice.total) / rate, 2)
        if amount_usd < 1.0:
            amount_usd = 1.0

        payload = {
            'amount': f"{amount_usd:.2f}",
            'currency': 'USD',
            'order_id': str(invoice.invoice_number),
            'url_return': f"https://velohoster.com/dashboard/?tab=invoices&paid_invoice={invoice.id}",
            'url_callback': callback_url,
            'is_payment_multiple': False,
            'lifetime': 3600,
        }

        sign = self._generate_sign(payload)
        headers = {
            'merchant': self.merchant_id,
            'sign': sign,
            'Content-Type': 'application/json',
        }

        url = f"{self.BASE_URL}/payment"
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=20)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"Cryptomus payment session failed: {exc}")

        if data.get('state') != 0:
            raise PaymentGatewayError(f"Cryptomus error: {data.get('message', 'Unknown error')}", detail=data)

        result = data.get('result', {})
        payment_id = result.get('uuid')
        if not payment_id:
            raise PaymentGatewayError('Cryptomus did not return a payment ID.')

        # Persist the exact USD checkout quote. The exchange rate can change
        # before the IPN arrives, so the callback must match this stored quote.
        Transaction.objects.create(
            invoice=invoice,
            user=invoice.user,
            gateway='cryptomus',
            status=Transaction.Status.PENDING,
            gateway_transaction_id=payment_id,
            amount=Decimal(payload['amount']),
            currency='USD',
            gateway_response={'checkout': result, 'quoted_amount': payload['amount']},
        )
        return {
            'payment_url': result.get('url'),
            'payment_id': payment_id,
            'gateway': 'cryptomus',
        }

    def verify_ipn(self, request_data: dict, request_headers: dict) -> bool:
        if not self.payment_api_key:
            raise InvalidIPNSignature("Cryptomus API key missing on server.")

        import base64
        import hashlib
        import json

        data_copy = dict(request_data)
        sign = data_copy.pop('sign', None)
        if not sign:
            raise InvalidIPNSignature("Cryptomus webhook missing signature ('sign').")

        data_json = json.dumps(data_copy, separators=(',', ':'))
        encoded = base64.b64encode(data_json.encode('utf-8')).decode('utf-8')
        computed_sign = hashlib.md5((encoded + self.payment_api_key).encode('utf-8')).hexdigest()

        if sign != computed_sign:
            raise InvalidIPNSignature("Cryptomus signature verification failed.")

        status = data_copy.get('status', '').lower()
        if status not in ('paid', 'paid_over'):
            raise InvalidIPNSignature(f"Cryptomus payment status not paid: {status}")

        return True

    def get_payment_status(self, payment_id: str) -> dict:
        payload = {'uuid': payment_id}
        sign = self._generate_sign(payload)
        headers = {'merchant': self.merchant_id, 'sign': sign, 'Content-Type': 'application/json'}
        url = f"{self.BASE_URL}/payment/info"
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=15)
            return response.json()
        except requests.RequestException as exc:
            raise PaymentGatewayError(f"Cryptomus status check failed: {exc}")


# ─── WebKoders Gateway (MFS & Card Checkout) ─────────────────────────────────

class WebKodersGateway(BasePaymentGateway):
    """
    WebKoders Payment Gateway.
    URL: https://payment.webkoders.com
    API: POST /api/v1/checkout/create/
    Header: X-API-KEY: {GATEWAY_API_KEY}
    Webhook Signature: HMAC-SHA256 with GATEWAY_API_SECRET in X-Signature header.
    """

    def __init__(self):
        try:
            from core.models import SiteSetting
            site = SiteSetting.get_settings()
            self.base_url = (site.webkoders_base_url or getattr(settings, 'GATEWAY_BASE_URL', 'https://payment.webkoders.com')).rstrip('/')
            self.api_key = (site.webkoders_api_key or getattr(settings, 'GATEWAY_API_KEY', '')).strip()
            self.api_secret = (site.webkoders_api_secret or getattr(settings, 'GATEWAY_API_SECRET', '')).strip()
            self.webhook_url = (getattr(site, 'webkoders_webhook_url', '') or getattr(settings, 'GATEWAY_WEBHOOK_URL', '')).strip()
        except Exception:
            self.base_url = getattr(settings, 'GATEWAY_BASE_URL', 'https://payment.webkoders.com').rstrip('/')
            self.api_key = getattr(settings, 'GATEWAY_API_KEY', '').strip()
            self.api_secret = getattr(settings, 'GATEWAY_API_SECRET', '').strip()
            self.webhook_url = getattr(settings, 'GATEWAY_WEBHOOK_URL', '').strip()

    def initiate_payment(self, invoice: Invoice, customer, callback_url: Optional[str] = None, return_url: Optional[str] = None) -> dict:
        """
        Creates a checkout session on WebKoders Gateway.
        Returns dict with 'payment_url' key for client redirect.
        """
        customer_name = customer.get_full_name() if hasattr(customer, 'get_full_name') and customer.get_full_name() else getattr(customer, 'email', 'Customer')
        
        customer_phone = ''
        if hasattr(customer, 'profile') and customer.profile and getattr(customer.profile, 'phone', None):
            customer_phone = customer.profile.phone
        elif getattr(customer, 'phone', None):
            customer_phone = customer.phone

        # Prioritize merchant configured webhook URL from Admin Settings
        effective_callback = self.webhook_url or callback_url
        if not effective_callback or any(x in str(effective_callback) for x in ('testserver', 'localhost', '127.0.0.1')):
            effective_callback = 'https://velohoster.com/payments/webhook/'

        # Ensure valid public return URL
        if return_url and any(x in str(return_url) for x in ('testserver', 'localhost', '127.0.0.1')):
            return_url = f'https://velohoster.com/payments/complete/?order_id={invoice.id}'

        payload = {
            "amount": str(invoice.total),
            "currency": getattr(invoice, 'currency', 'BDT') or 'BDT',
            "order_id": str(invoice.id),
            "customer_name": customer_name,
            "customer_email": getattr(customer, 'email', None),
            "customer_phone": customer_phone or '01700000000',
            "callback_url": effective_callback,
            "metadata": {
                "invoice_id": str(invoice.id),
                "invoice_number": str(invoice.invoice_number),
                "local_order_id": str(invoice.id),
            },
        }
        if return_url:
            payload["return_url"] = return_url

        headers = {
            "X-API-KEY": self.api_key,
            "Content-Type": "application/json",
        }

        try:
            url = f"{self.base_url}/api/v1/checkout/create/"
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            response.raise_for_status()
            data = response.json()
        except requests.HTTPError as exc:
            err_body = exc.response.text if hasattr(exc, 'response') and exc.response is not None else str(exc)
            logger.error("WebKoders checkout creation failed HTTP %s: %s", exc.response.status_code if exc.response is not None else 'unknown', err_body)
            raise PaymentGatewayError(f"WebKoders checkout failed: {err_body}")
        except requests.RequestException as exc:
            logger.error("WebKoders checkout network error: %s", exc)
            raise PaymentGatewayError(f"WebKoders checkout network error: {exc}")

        checkout_url = data.get("checkout_url")
        if not checkout_url:
            raise PaymentGatewayError(f"WebKoders gateway did not return checkout_url: {data}")

        return {
            "payment_url": checkout_url,
            "invoice_id": data.get("invoice_id"),
            "reference_id": data.get("reference_id"),
            "gateway": "webkoders",
        }

    def verify_ipn(self, request_body: bytes, request_headers: dict) -> bool:
        """
        Verify the HMAC-SHA256 signature from X-Signature header using GATEWAY_API_SECRET.
        """
        if not self.api_secret:
            raise InvalidIPNSignature("GATEWAY_API_SECRET is missing on server.")

        expected = hmac.new(
            self.api_secret.encode('utf-8'),
            request_body,
            hashlib.sha256,
        ).hexdigest()

        received = request_headers.get("X-Signature") or request_headers.get("HTTP_X_SIGNATURE") or request_headers.get("x-signature") or ""
        if not received or not hmac.compare_digest(expected, received):
            raise InvalidIPNSignature("WebKoders webhook signature verification failed.")

        return True

    def get_payment_status(self, payment_id: str) -> dict:
        url = f"{self.base_url}/api/v1/checkout/{payment_id}/status/"
        headers = {"X-API-KEY": self.api_key}
        try:
            res = requests.get(url, headers=headers, timeout=15)
            return res.json()
        except Exception as exc:
            return {"error": str(exc)}


# ─── Gateway Factory ──────────────────────────────────────────────────────────

_GATEWAY_REGISTRY: dict[str, type[BasePaymentGateway]] = {
    'webkoders': WebKodersGateway,
    'online': WebKodersGateway,
    'bkash': BKashGateway,
    'sslcommerz': SSLCommerzGateway,
    'cryptomus': CryptomusGateway,
}


def get_payment_gateway(name: str) -> BasePaymentGateway:
    """
    Return an initialised payment gateway instance.

    Args:
        name: Gateway identifier ('bkash', 'sslcommerz', 'cryptomus').

    Raises:
        PaymentGatewayError: If gateway name is not registered.
    """
    gateway_class = _GATEWAY_REGISTRY.get(name.lower())
    if gateway_class is None:
        raise PaymentGatewayError(
            f"Unknown payment gateway: '{name}'. "
            f"Available: {list(_GATEWAY_REGISTRY.keys())}"
        )
    return gateway_class()
