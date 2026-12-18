"""
Hosting Oxygen (ProductsReseller WHMCS Addon) Driver
====================================================
Interacts with the ProductsReseller REST API.

Endpoint:
    https://{host}/modules/addons/ProductsReseller/api/index.php{action}

Auth Headers:
    username: <reseller_email>
    token:    base64(hmac_sha256(key="<email>:<UTC yy-mm-dd HH>", msg="<api_key>").hexdigest())
"""
import base64
import hashlib
import hmac
import logging
from datetime import UTC, datetime
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from core.exceptions import (
    ProvisioningError,
    ServerDriverError,
    SuspensionError,
    TerminationError,
)

from .base import AccountInfo, BaseServerDriver

logger = logging.getLogger(__name__)

# Map HostPro BillingCycle values to WHMCS / ProductsReseller cycle strings
_CYCLE_MAP: dict[str, str] = {
    'monthly': 'monthly',
    'quarterly': 'quarterly',
    'semi_annual': 'semiannually',
    'semiannually': 'semiannually',
    'annual': 'annually',
    'annually': 'annually',
    'biennial': 'biennially',
    'biennially': 'biennially',
    'triennial': 'triennially',
    'triennially': 'triennially',
}


def encode_php_form(params: dict[str, Any], prefix: str = '') -> list[tuple[str, str]]:
    """
    Flatten nested dicts/lists into PHP http_build_query()-compatible
    (key, value) pairs for application/x-www-form-urlencoded bodies.
    """
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        field_key = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            pairs.extend(encode_php_form(value, field_key))
        elif isinstance(value, (list, tuple)):
            for idx, item in enumerate(value):
                item_key = f"{field_key}[{idx}]"
                if isinstance(item, dict):
                    pairs.extend(encode_php_form(item, item_key))
                else:
                    pairs.append((item_key, str(item)))
        elif value is not None:
            pairs.append((field_key, str(value)))
    return pairs


class ProductsResellerDriver(BaseServerDriver):
    """
    Driver for Hosting Oxygen / WHMCS ProductsReseller Addon API.

    Server configuration in Django Admin:
      - hostname:     panel.hostingoxygen.com
      - port:         443
      - api_username: reseller email (e.g. kobir6562@gmail.com)
      - api_token:    ProductsReseller API Key (stored encrypted)
    HostingPackage configuration:
      - panel_package_name: ProductsReseller Product ID (e.g. "1")
    """

    API_BASE_PATH = '/modules/addons/ProductsReseller/api/index.php'

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        api_token: str,
        use_ssl: bool = True,
    ):
        super().__init__(host, port, username, api_token, use_ssl)
        scheme = 'https' if use_ssl else 'http'
        clean_host = host.strip().rstrip('/')
        if clean_host.startswith(('http://', 'https://')):
            base = clean_host
        elif port in (80, 443, 0, None):
            base = f"{scheme}://{clean_host}"
        else:
            base = f"{scheme}://{clean_host}:{port}"
        self._api_endpoint = f"{base}{self.API_BASE_PATH}"
        self._session = self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
        return session

    def _generate_token(self, now: datetime | None = None) -> str:
        """
        Generate the time-scoped HMAC-SHA256 token expected by ProductsReseller:
            base64_encode(hash_hmac("sha256", api_key, email . ":" . gmdate("y-m-d H")))
        """
        utc_now = (now or datetime.now(UTC)).astimezone(UTC)
        key_str = f"{self.username}:{utc_now.strftime('%y-%m-%d %H')}"
        hex_digest = hmac.new(
            key_str.encode('utf-8'),
            self.api_token.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        return base64.b64encode(hex_digest.encode('utf-8')).decode('ascii')

    def _headers(self) -> dict[str, str]:
        return {
            'username': self.username,
            'token': self._generate_token(),
        }

    def _request(
        self,
        method: str,
        action: str,
        params: dict[str, Any] | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        """Execute an authenticated HTTP request against the ProductsReseller API."""
        action_path = action if action.startswith('/') else f"/{action}"
        url = f"{self._api_endpoint}{action_path}"

        try:
            if method.upper() == 'GET':
                response = self._session.get(
                    url,
                    headers=self._headers(),
                    params=params,
                    timeout=timeout,
                    verify=self.use_ssl,
                )
            else:
                encoded_body = encode_php_form(params) if params else None
                response = self._session.request(
                    method.upper(),
                    url,
                    headers=self._headers(),
                    data=encoded_body,
                    timeout=timeout,
                    verify=self.use_ssl,
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise ServerDriverError(
                    f"ProductsReseller returned invalid JSON (HTTP {response.status_code}) on '{action_path}': {exc}"
                )

            if response.status_code >= 400:
                err_msg = self._extract_error(data) or f"HTTP {response.status_code}"
                raise ServerDriverError(
                    f"ProductsReseller API error on '{action_path}': {err_msg}",
                    detail={'status_code': response.status_code, 'response': data},
                )

            if isinstance(data, dict) and (data.get('error') or data.get('errors')):
                err_msg = self._extract_error(data)
                raise ServerDriverError(
                    f"ProductsReseller API error on '{action_path}': {err_msg}",
                    detail={'response': data},
                )

            return data if isinstance(data, dict) else {'data': data}

        except requests.exceptions.Timeout:
            raise ServerDriverError(
                f"ProductsReseller API timeout calling '{action_path}' on {self.host}"
            )
        except requests.exceptions.ConnectionError as exc:
            raise ServerDriverError(
                f"ProductsReseller connection failed to {self.host}: {exc}"
            )

    @staticmethod
    def _extract_error(data: Any) -> str:
        if isinstance(data, dict):
            if data.get('error'):
                return str(data['error'])
            if data.get('errors'):
                errs = data['errors']
                return '; '.join(str(e) for e in errs) if isinstance(errs, list) else str(errs)
            if data.get('message'):
                return str(data['message'])
        return str(data)

    def create_account(
        self,
        domain: str,
        username: str,
        password: str,
        package_name: str,
        email: str,
        cycle: str = 'monthly',
        nsprefix: list[str] | None = None,
        fields: dict[str, Any] | None = None,
        configurations: dict[str, Any] | None = None,
    ) -> dict:
        """
        Place a reseller product order via POST /order/products/{product_id}.

        Args:
            domain:         Hostname / primary domain (mapped to `hostname`).
            username:       Account username.
            password:       Account password.
            package_name:   ProductsReseller product ID (e.g. "1").
            email:          Client email (kept local; reseller auth uses self.username).
            cycle:          Billing cycle (normalized via _CYCLE_MAP).
            nsprefix:       Optional list of nameserver prefixes, e.g. ["ns1", "ns2"].
            fields:         Optional custom fields dict, e.g. {"ciuser": "..."}.
            configurations: Optional configurable options dict.
        """
        product_id = str(package_name).strip()
        if not product_id:
            raise ProvisioningError(
                "ProductsReseller product ID (package.panel_package_name) is required."
            )

        normalized_cycle = _CYCLE_MAP.get(cycle.lower(), cycle.lower())
        payload: dict[str, Any] = {
            'cycle': normalized_cycle,
            'hostname': domain,
            'username': username,
            'password': password,
        }
        if nsprefix:
            payload['nsprefix'] = list(nsprefix)
        if fields:
            payload['fields'] = dict(fields)
        if configurations:
            payload['configurations'] = dict(configurations)

        logger.info(
            "ProductsReseller: Ordering product_id=%s domain=%s cycle=%s",
            product_id, domain, normalized_cycle,
        )

        try:
            result = self._request('POST', f'/order/products/{product_id}', params=payload)
        except ServerDriverError as exc:
            raise ProvisioningError(str(exc), detail=getattr(exc, 'detail', None)) from exc

        return {
            'success': True,
            'message': f"Order placed for {domain} (product #{product_id}).",
            'data': result,
        }

    def suspend_account(self, username: str, reason: str = '') -> dict:
        """Suspend an ordered service via ProductsReseller API."""
        try:
            result = self._request(
                'POST',
                f'/services/{username}/suspend',
                params={'reason': reason} if reason else None,
            )
            return {'success': True, 'message': f'{username} suspended.', 'data': result}
        except ServerDriverError as exc:
            raise SuspensionError(str(exc), detail=getattr(exc, 'detail', None)) from exc

    def unsuspend_account(self, username: str) -> dict:
        """Unsuspend an ordered service via ProductsReseller API."""
        try:
            result = self._request('POST', f'/services/{username}/unsuspend')
            return {'success': True, 'message': f'{username} unsuspended.', 'data': result}
        except ServerDriverError as exc:
            raise SuspensionError(str(exc), detail=getattr(exc, 'detail', None)) from exc

    def terminate_account(self, username: str) -> dict:
        """Terminate/cancel an ordered service via ProductsReseller API."""
        try:
            result = self._request('POST', f'/services/{username}/terminate')
            return {'success': True, 'message': f'{username} terminated.', 'data': result}
        except ServerDriverError as exc:
            raise TerminationError(str(exc), detail=getattr(exc, 'detail', None)) from exc

    def get_account_info(self, username: str) -> AccountInfo:
        """Fetch service/account info or test API connectivity."""
        data = self._request('GET', '/products')
        return AccountInfo(
            username=username,
            domain=self.host,
            ip='',
            package=str(len(data.get('data', data)) if isinstance(data, dict) else ''),
        )

    def change_package(self, username: str, new_package_name: str) -> dict:
        """Upgrade/downgrade is handled via ProductsReseller order/service endpoints."""
        raise ServerDriverError(
            "Package changes are not directly supported via ProductsReseller driver."
        )

    def list_packages(self) -> list[dict]:
        """Fetch available reseller products with pricing from GET /products?withpricing=1."""
        data = self._request('GET', '/products', params={'withpricing': 1})
        if isinstance(data.get('products'), list):
            return data['products']
        if isinstance(data.get('data'), list):
            return data['data']
        return [data]

    def test_connection(self) -> dict:
        """Verify API credentials and IP whitelist against GET /products."""
        data = self._request('GET', '/products')
        return {
            'success': True,
            'message': 'ProductsReseller API connection verified.',
            'data': data,
        }
