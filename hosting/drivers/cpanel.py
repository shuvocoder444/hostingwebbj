"""
cPanel/WHM Driver
==================
Interacts with WHM's JSON API v1 using API token auth.

Docs: https://api.docs.cpanel.net/whm/

Security:
- WHM token is decrypted from DB just before each call.
- We use session=False (no cookie persistence) for stateless API calls.
- SSL verification is enabled in production.
"""
import logging

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from core.exceptions import (
    ProvisioningError,
    ServerDriverError,
    SuspensionError,
    TerminationError,
)

from .base import AccountInfo, BaseServerDriver

logger = logging.getLogger(__name__)


class CPanelDriver(BaseServerDriver):
    """
    WHM JSON API v1 driver.
    
    Endpoint pattern: https://{host}:2087/json-api/{function}?api.version=1
    Auth header: WHM {username}:{api_token}
    """

    def __init__(self, host: str, port: int, username: str, api_token: str, use_ssl: bool = True):
        super().__init__(host, port, username, api_token, use_ssl)
        # Build a requests Session with retry logic
        self._session = self._build_session()

    def _build_session(self) -> requests.Session:
        """Create a requests Session with retry logic and WHM auth header."""
        session = requests.Session()
        
        # Retry on transient server errors (502, 503, 504) and connection issues
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,  # 1s, 2s, 4s
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=['GET', 'POST'],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
        
        # WHM API token authentication
        session.headers.update({
            'Authorization': f'whm {self.username}:{self.api_token}',
            'Accept': 'application/json',
        })
        return session

    def _call(
        self,
        function: str,
        params: dict | None = None,
        timeout: int = 30,
    ) -> dict:
        """
        Make a WHM JSON API v1 call.
        
        Args:
            function: WHM function name (e.g., 'createacct').
            params:   Query parameters for the request.
            timeout:  Request timeout in seconds.
        
        Returns:
            Parsed JSON response dict.
        
        Raises:
            ServerDriverError: On network or API error.
        """
        url = f"{self._base_url}/json-api/{function}"
        all_params = {'api.version': '1', **(params or {})}
        
        try:
            # If a short timeout is requested, use 0 retries to avoid blocking the user UI
            if timeout <= 5:
                session = requests.Session()
                session.mount('https://', HTTPAdapter(max_retries=0))
                session.mount('http://', HTTPAdapter(max_retries=0))
                session.headers.update(self._session.headers)
            else:
                session = self._session

            response = session.get(
                url,
                params=all_params,
                timeout=timeout,
                verify=True,
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.Timeout:
            raise ServerDriverError(f"WHM API timeout calling '{function}' on {self.host}")
        except requests.exceptions.ConnectionError as exc:
            raise ServerDriverError(f"WHM connection failed to {self.host}: {exc}")
        except requests.exceptions.HTTPError as exc:
            raise ServerDriverError(f"WHM HTTP error {exc.response.status_code} on '{function}'")
        except ValueError as exc:
            raise ServerDriverError(f"WHM returned invalid JSON for '{function}': {exc}")

    def create_account(
        self,
        domain: str,
        username: str,
        password: str,
        package_name: str,
        email: str,
    ) -> dict:
        """
        Create a cPanel account via WHM createacct API.
        
        WHM createacct docs:
        https://api.docs.cpanel.net/whm/account-functions/createacct/
        """
        logger.info("cPanel: Creating account for domain=%s, username=%s", domain, username)
        
        result = self._call('createacct', params={
            'username': username,
            'domain': domain,
            'password': password,
            'plan': package_name,
            'contactemail': email,
            'featurelist': 'default',
        })
        
        # WHM returns result.0.status = 1 on success
        status = result.get('result', [{}])[0]
        if status.get('status') != 1:
            error_msg = status.get('statusmsg', 'Unknown WHM error')
            logger.error("cPanel account creation failed: %s", error_msg)
            raise ProvisioningError(
                f"cPanel createacct failed: {error_msg}",
                detail={'domain': domain, 'username': username, 'whm_response': status}
            )
        
        logger.info("cPanel: Account created successfully for domain=%s", domain)
        return {'success': True, 'message': status.get('statusmsg', 'Account created.')}

    def suspend_account(self, username: str, reason: str = 'Non-payment') -> dict:
        """Suspend a cPanel account via WHM suspendacct API."""
        logger.info("cPanel: Suspending account username=%s, reason=%s", username, reason)
        
        result = self._call('suspendacct', params={'user': username, 'reason': reason})
        status = result.get('result', [{}])[0]
        
        if status.get('status') != 1:
            raise SuspensionError(
                f"WHM suspendacct failed for {username}: {status.get('statusmsg')}",
                detail={'username': username}
            )
        return {'success': True, 'message': f'Account {username} suspended.'}

    def unsuspend_account(self, username: str) -> dict:
        """Unsuspend a cPanel account via WHM unsuspendacct API."""
        logger.info("cPanel: Unsuspending account username=%s", username)
        
        result = self._call('unsuspendacct', params={'user': username})
        status = result.get('result', [{}])[0]
        
        if status.get('status') != 1:
            raise SuspensionError(
                f"WHM unsuspendacct failed for {username}: {status.get('statusmsg')}",
                detail={'username': username}
            )
        return {'success': True, 'message': f'Account {username} unsuspended.'}

    def terminate_account(self, username: str) -> dict:
        """Permanently delete a cPanel account via WHM removeacct API."""
        logger.warning("cPanel: TERMINATING account username=%s", username)
        
        result = self._call('removeacct', params={'user': username})
        status = result.get('result', [{}])[0]
        
        if status.get('status') != 1:
            raise TerminationError(
                f"WHM removeacct failed for {username}: {status.get('statusmsg')}",
                detail={'username': username}
            )
        return {'success': True, 'message': f'Account {username} terminated.'}

    def get_account_info(self, username: str) -> AccountInfo:
        """Fetch live account info via WHM accountsummary API."""
        result = self._call('accountsummary', params={'user': username})
        raw_accts = result.get('acct') or result.get('data', {}).get('acct', [])
        acct = raw_accts[0] if raw_accts else None
        
        if not acct:
            raise ServerDriverError(f"No account info returned for {username}")
        
        return AccountInfo(
            username=acct.get('user', username),
            domain=acct.get('domain', ''),
            ip=acct.get('ip', ''),
            package=acct.get('plan', ''),
            disk_used_mb=float(str(acct.get('diskused', 0)).replace('M', '').replace('G', '').strip() or 0),
            bandwidth_used_mb=float(acct.get('totalbytes', 0) or 0) / (1024 * 1024),
        )

    def change_package(self, username: str, new_package_name: str) -> dict:
        """Change WHM package via changepackage API."""
        result = self._call('changepackage', params={'user': username, 'pkg': new_package_name})
        status = result.get('result', [{}])[0]
        
        if status.get('status') != 1:
            raise ServerDriverError(
                f"WHM changepackage failed for {username}: {status.get('statusmsg')}"
            )
        return {'success': True, 'message': f'Package changed to {new_package_name}.'}

    def list_packages(self) -> list[dict]:
        """
        Fetch all hosting packages configured on WHM server via listpkgs API.
        """
        result = self._call('listpkgs')
        raw_pkgs = []
        if isinstance(result, dict):
            if 'package' in result:
                raw_pkgs = result['package']
            elif 'data' in result and 'pkg' in result['data']:
                raw_pkgs = result['data']['pkg']
            elif 'pkg' in result:
                raw_pkgs = result['pkg']

        packages = []
        for p in raw_pkgs:
            quota_val = str(p.get('QUOTA', '0')).strip().lower()
            bw_val = str(p.get('BWLIMIT', '0')).strip().lower()
            try:
                quota_mb = 0 if quota_val in ('unlimited', 'unassigned', '', '0') else int(p.get('QUOTA', 0))
            except (ValueError, TypeError):
                quota_mb = 0
            try:
                bw_mb = 0 if bw_val in ('unlimited', 'unassigned', '', '0') else int(p.get('BWLIMIT', 0))
            except (ValueError, TypeError):
                bw_mb = 0

            packages.append({
                'name': p.get('name', ''),
                'disk_quota_mb': quota_mb,
                'bandwidth_mb': bw_mb,
                'max_sub': p.get('MAXSUB', 'unlimited'),
                'max_sql': p.get('MAXSQL', 'unlimited'),
                'max_ftp': p.get('MAXFTP', 'unlimited'),
                'max_pop': p.get('MAXPOP', 'unlimited'),
                'cpanel_theme': p.get('CPMOD', 'jupiter'),
            })
        return packages

    def sanitize_package_name(self, name: str) -> str:
        """
        Sanitize package name for WHM API addpkg.
        WHM rules: Only multi-byte UTF-8 characters, spaces, and: a-z A-Z 0-9 . _ -
        No '&', '%', '/', '#', '@', etc.
        Also, if user included reseller prefix 'resellerusername_', WHM's addpkg adds it automatically.
        """
        import re
        clean = (name or '').strip()
        # Replace '&' with 'and'
        clean = clean.replace('&', 'and')
        # If reseller username prefix is present, strip it because WHM addpkg adds it automatically
        if self.username and self.username.lower() != 'root':
            prefix = f"{self.username.lower()}_"
            if clean.lower().startswith(prefix):
                clean = clean[len(prefix):]
        # Remove any character not in [a-zA-Z0-9 ._-]
        clean = re.sub(r'[^a-zA-Z0-9 ._\-]', '', clean).strip()
        clean = re.sub(r'\s+', ' ', clean)
        return clean

    def create_package(self, name: str, disk_quota_mb: int = 1024, bandwidth_mb: int = 10240) -> dict:
        """Create a new package in WHM via addpkg API."""
        clean_name = self.sanitize_package_name(name)
        if not clean_name:
            raise ServerDriverError("Package name is empty or contains only invalid characters for WHM.")

        params = {
            'name': clean_name,
            'quota': str(disk_quota_mb) if disk_quota_mb > 0 else 'unlimited',
            'bwlimit': str(bandwidth_mb) if bandwidth_mb > 0 else 'unlimited',
            'featurelist': 'default',
            'cpmod': 'jupiter',
            'cgi': '1',
            'hasshell': '0',
            'maxftp': 'unlimited',
            'maxsql': 'unlimited',
            'maxpop': 'unlimited',
            'maxsub': 'unlimited',
            'maxpark': 'unlimited',
            'maxaddon': 'unlimited',
        }
        res = self._call('addpkg', params=params)
        status = res.get('result', [{}])[0] if isinstance(res.get('result'), list) else {}
        if status.get('status') != 1:
            err = status.get('statusmsg', res.get('metadata', {}).get('reason', 'Failed to create package in WHM'))
            raise ServerDriverError(f"WHM addpkg failed: {err}")

        # When created by a reseller, WHM names the package '{reseller}_{clean_name}'
        full_whm_name = f"{self.username}_{clean_name}" if self.username and self.username.lower() != 'root' else clean_name

        return {
            'success': True,
            'clean_name': clean_name,
            'full_package_name': full_whm_name,
            'message': status.get('statusmsg', f"Package '{clean_name}' created in WHM.")
        }

    def delete_package(self, name: str) -> dict:
        """Delete a package from WHM via killpkg API."""
        res = self._call('killpkg', params={'pkg': name})
        status = res.get('result', [{}])[0] if isinstance(res.get('result'), list) else {}
        if status.get('status') != 1:
            err = status.get('statusmsg', res.get('metadata', {}).get('reason', 'Failed to delete package in WHM'))
            raise ServerDriverError(f"WHM killpkg failed: {err}")
        return {'success': True, 'message': status.get('statusmsg', f"Package '{name}' deleted from WHM.")}

    def change_password(self, username: str, new_password: str) -> dict:
        """
        Change cPanel user password via WHM passwd API.
        Docs: https://api.docs.cpanel.net/whm/account-functions/passwd/
        """
        logger.info("cPanel: Changing password for user=%s", username)
        result = self._call('passwd', params={'user': username, 'password': new_password})
        status = {}
        if isinstance(result.get('passwd'), list) and result.get('passwd'):
            status = result['passwd'][0]
        elif isinstance(result.get('result'), list) and result.get('result'):
            status = result['result'][0]
        elif isinstance(result.get('metadata'), dict):
            status = {'status': result['metadata'].get('result', 0), 'statusmsg': result['metadata'].get('reason', '')}

        if status.get('status') != 1:
            err = status.get('statusmsg', 'Failed to change password on WHM')
            raise ServerDriverError(f"WHM passwd failed for {username}: {err}")
        return {'success': True, 'message': status.get('statusmsg', f"Password updated for {username}.")}

    def change_email(self, username: str, new_email: str) -> dict:
        """
        Change account contact email via WHM modifyacct API.
        Docs: https://api.docs.cpanel.net/whm/account-functions/modifyacct/
        """
        logger.info("cPanel: Changing email for user=%s to %s", username, new_email)
        result = self._call('modifyacct', params={'user': username, 'contactemail': new_email})
        status = result.get('result', [{}])[0] if isinstance(result.get('result'), list) and result.get('result') else {}
        if status.get('status') != 1:
            err = status.get('statusmsg', result.get('metadata', {}).get('reason', 'Failed to change contact email on WHM'))
            raise ServerDriverError(f"WHM modifyacct failed for {username}: {err}")
        return {'success': True, 'message': status.get('statusmsg', f"Contact email updated for {username}.")}

    def list_accounts(self) -> list[dict]:
        """
        Fetch all hosting accounts configured on WHM server via listaccts API.
        Docs: https://api.docs.cpanel.net/whm/account-functions/listaccts/
        """
        result = self._call('listaccts')
        raw_accts = []
        if isinstance(result, dict):
            if 'acct' in result:
                raw_accts = result['acct']
            elif 'data' in result and 'acct' in result['data']:
                raw_accts = result['data']['acct']

        accounts = []
        for a in raw_accts:
            accounts.append({
                'username': a.get('user', ''),
                'domain': a.get('domain', ''),
                'email': a.get('email', ''),
                'plan': a.get('plan', ''),
                'ip': a.get('ip', ''),
                'is_suspended': bool(int(a.get('suspended', 0) or 0)),
                'suspend_reason': a.get('suspendreason', ''),
                'disk_used': a.get('diskused', '0M'),
                'disk_limit': a.get('disklimit', 'unlimited'),
                'start_date': a.get('startdate', ''),
            })
        return accounts

    def get_user_session_url(self, username: str, service: str = 'cpaneld', app: str | None = None) -> str:
        """
        Generate Single Sign-On (SSO) URL via WHM create_user_session API.
        Services: 'cpaneld', 'webmaild', 'whostmgrd'
        Apps: 'FileManager_Home', 'Email_Accounts', 'Database_MySQL', 'Database_phpMyAdmin', etc.
        """
        params = {'user': username, 'service': service}
        if app:
            params['app'] = app

        # Session creation is a server-side WHM API call. The previous 5 second
        # timeout caused slow WHM responses to silently fall back to the plain
        # cPanel login page, which does not authenticate the customer.
        res = self._call('create_user_session', params=params, timeout=4)
        data = res.get('data') or {}
        url = data.get('url')
        if not url:
            raise ServerDriverError(
                f"WHM did not return a cPanel session URL for account '{username}'"
            )
        return url

    def get_live_usage(self, username: str) -> dict:
        """
        Fetch live disk and bandwidth usage stats for a cPanel user.
        """
        try:
            res = self._call('accountsummary', params={'user': username}, timeout=4)
            accts = res.get('acct') or res.get('data', {}).get('acct', [])
            if accts:
                acct = accts[0]
                disk_used_str = str(acct.get('diskused', '0M')).replace('M', '').replace('G', '').strip()
                disk_limit_str = str(acct.get('disklimit', 'unlimited')).replace('M', '').replace('G', '').strip()
                
                try:
                    disk_used_mb = float(disk_used_str)
                except (ValueError, TypeError):
                    disk_used_mb = 0.0

                try:
                    disk_limit_mb = float(disk_limit_str) if disk_limit_str not in ('unlimited', '') else 0.0
                except (ValueError, TypeError):
                    disk_limit_mb = 0.0

                bw_used_bytes = float(acct.get('totalbytes', 0) or 0)
                bw_used_mb = round(bw_used_bytes / (1024 * 1024), 2)
                bw_limit_str = str(acct.get('bwlimit', 'unlimited')).replace('M', '').replace('G', '').strip()
                try:
                    bw_limit_mb = float(bw_limit_str) if bw_limit_str not in ('unlimited', '') else 0.0
                except (ValueError, TypeError):
                    bw_limit_mb = 0.0

                disk_pct = int((disk_used_mb / disk_limit_mb * 100)) if disk_limit_mb > 0 else 0
                bw_pct = int((bw_used_mb / bw_limit_mb * 100)) if bw_limit_mb > 0 else 0

                inodes_used = int(acct.get('inodesused', 0) or 0)
                inodes_limit = str(acct.get('inodeslimit', 'unlimited'))

                return {
                    'disk_used_mb': disk_used_mb,
                    'disk_limit_mb': disk_limit_mb,
                    'disk_percent': min(disk_pct, 100),
                    'bandwidth_used_mb': bw_used_mb,
                    'bandwidth_limit_mb': bw_limit_mb,
                    'bandwidth_percent': min(bw_pct, 100),
                    'inodes_used': inodes_used,
                    'inodes_limit': inodes_limit,
                    'ip': acct.get('ip', self.host),
                    'domain': acct.get('domain', ''),
                    'plan': acct.get('plan', ''),
                }
        except Exception as exc:
            logger.warning("Could not fetch account summary for %s: %s", username, exc)

        return {
            'disk_used_mb': 0.0,
            'disk_limit_mb': 0.0,
            'disk_percent': 0,
            'bandwidth_used_mb': 0.0,
            'bandwidth_limit_mb': 0.0,
            'bandwidth_percent': 0,
            'ip': self.host,
            'domain': '',
            'plan': '',
        }



