"""Zero-dependency OAuth 2.0 (Authorization Code + PKCE) and XOAUTH2 support for t-mail.

Supports Google (Gmail / Workspace), Microsoft 365 / Outlook, and custom OAuth2 providers
using only Python's standard library (`urllib.request`, `http.server`, `hashlib`, `secrets`).
Refresh tokens are stored strictly in t-mail's encrypted credential store (OS Keychain / DPAPI / Vault).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from tmail.secrets_store import (
    SecretStoreError,
    detect_os_keyring_backend,
    get_keyring_secret,
    get_vault_secret,
    store_keyring_secret,
    store_vault_secret,
)


class OAuthError(Exception):
    """Raised when OAuth2 login or token refresh fails."""


@dataclass(frozen=True)
class OAuthProviderPreset:
    key: str
    label: str
    auth_url: str
    token_url: str
    scope: str


OAUTH_PRESETS: Dict[str, OAuthProviderPreset] = {
    "gmail": OAuthProviderPreset(
        key="gmail",
        label="Google / Gmail (SMTP + IMAP XOAUTH2)",
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scope="https://mail.google.com/",
    ),
    "outlook": OAuthProviderPreset(
        key="outlook",
        label="Microsoft 365 / Outlook (SMTP + IMAP XOAUTH2)",
        auth_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
        scope=(
            "offline_access "
            "https://outlook.office.com/SMTP.Send "
            "https://outlook.office.com/IMAP.AccessAsUser.All"
        ),
    ),
}


def build_xoauth2_string(username: str, access_token: str) -> str:
    """Build raw SASL XOAUTH2 authentication string per RFC / Google / Microsoft specs."""
    return f"user={username}\x01auth=Bearer {access_token}\x01\x01"


def build_xoauth2_b64(username: str, access_token: str) -> str:
    """Base64-encoded SASL XOAUTH2 payload for SMTP AUTH XOAUTH2."""
    raw = build_xoauth2_string(username, access_token).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def generate_pkce_pair() -> Tuple[str, str]:
    """Generate (code_verifier, code_challenge) for OAuth2 PKCE (S256)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _validate_oauth_url(url: str, label: str) -> str:
    """Ensure OAuth endpoints use HTTPS (or loopback HTTP for local testing)."""
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and parsed.netloc:
        return cleaned
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return cleaned
    raise OAuthError(f"Unsafe {label}: must use https:// (got {url!r}).")


def _post_token(token_url: str, form_data: Dict[str, str]) -> Dict[str, Any]:
    validated_url = _validate_oauth_url(token_url, "OAuth token URL")
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        validated_url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise OAuthError(f"OAuth token endpoint returned HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise OAuthError(f"Failed to contact OAuth token endpoint: {exc}") from exc

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise OAuthError("OAuth token endpoint returned invalid JSON.") from exc
    if "error" in parsed:
        raise OAuthError(f"OAuth error: {parsed.get('error')} ({parsed.get('error_description', '')})")
    return parsed


def _run_local_callback_server(expected_state: str, timeout: int = 180) -> Tuple[str, str]:
    """Spin up an ephemeral 127.0.0.1 callback server and return (redirect_uri, auth_code)."""
    result: Dict[str, Optional[str]] = {"code": None, "error": None}
    done = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            qs = urllib.parse.parse_qs(parsed.query)
            state = (qs.get("state") or [""])[0]
            if not hmac.compare_digest(state, expected_state):
                result["error"] = "OAuth state mismatch (possible CSRF)."
            elif "error" in qs:
                result["error"] = (qs.get("error_description") or qs["error"])[0]
            elif "code" in qs:
                result["code"] = qs["code"][0]
            else:
                result["error"] = "Missing authorization code in callback."

            if result["error"]:
                body = (
                    "<html><body style='font-family:sans-serif;padding:2rem;'>"
                    "<h2>t-mail OAuth2 Failed</h2>"
                    "<p>Authorization could not be completed. Return to your terminal for details.</p>"
                    "</body></html>"
                ).encode("utf-8")
            else:
                body = (
                    "<html><body style='font-family:sans-serif;padding:2rem;'>"
                    "<h2>t-mail OAuth2 Complete</h2>"
                    "<p>You may close this browser tab and return to your terminal.</p>"
                    "</body></html>"
                ).encode("utf-8")
            self.send_response(400 if result["error"] else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    return redirect_uri, (server, done, result, timeout)  # type: ignore[return-value]


def run_oauth_login(
    *,
    provider: str,
    client_id: str,
    client_secret: str = "",
    auth_url: str = "",
    token_url: str = "",
    scope: str = "",
    no_browser: bool = False,
    timeout: int = 180,
) -> Dict[str, Any]:
    """Execute OAuth2 Authorization Code + PKCE flow and return token bundle dict."""
    preset = OAUTH_PRESETS.get(provider.lower())
    final_auth_url = auth_url or (preset.auth_url if preset else "")
    final_token_url = token_url or (preset.token_url if preset else "")
    final_scope = scope or (preset.scope if preset else "")
    if not final_auth_url or not final_token_url:
        raise OAuthError("OAuth auth_url and token_url are required for custom providers.")
    final_auth_url = _validate_oauth_url(final_auth_url, "OAuth authorization URL")
    final_token_url = _validate_oauth_url(final_token_url, "OAuth token URL")

    state = secrets.token_urlsafe(24)
    verifier, challenge = generate_pkce_pair()

    redirect_uri, server_pack = _run_local_callback_server(state, timeout=timeout)
    server, done, result, wait_sec = server_pack  # type: ignore[misc]

    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": final_scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    authorize_url = f"{final_auth_url}?{urllib.parse.urlencode(params)}"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        print(f"\nOpen this URL to authorize t-mail:\n  {authorize_url}\n")
        if not no_browser:
            try:
                webbrowser.open(authorize_url)
            except Exception:
                pass
        if not done.wait(wait_sec):
            raise OAuthError("Timed out waiting for OAuth2 browser callback.")
    finally:
        server.shutdown()
        server.server_close()

    if result["error"]:
        raise OAuthError(str(result["error"]))
    code = result["code"]
    if not code:
        raise OAuthError("No authorization code received.")

    form: Dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret

    token_resp = _post_token(final_token_url, form)
    expires_in = int(token_resp.get("expires_in", 3600))
    return {
        "provider": provider.lower(),
        "token_url": final_token_url,
        "client_id": client_id,
        "client_secret": client_secret,
        "scope": final_scope,
        "access_token": str(token_resp.get("access_token", "")),
        "refresh_token": str(token_resp.get("refresh_token", "")),
        "expires_at": int(time.time()) + max(60, expires_in - 60),
    }


def refresh_oauth_token(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Use a stored refresh_token to mint a fresh short-lived access_token."""
    refresh_token = str(bundle.get("refresh_token", ""))
    token_url = str(bundle.get("token_url", ""))
    client_id = str(bundle.get("client_id", ""))
    client_secret = str(bundle.get("client_secret", ""))
    if not refresh_token or not token_url or not client_id:
        raise OAuthError("Stored OAuth2 bundle is incomplete. Re-run `tmail oauth login`.")

    form: Dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        form["client_secret"] = client_secret

    token_resp = _post_token(token_url, form)
    expires_in = int(token_resp.get("expires_in", 3600))
    updated = dict(bundle)
    updated["access_token"] = str(token_resp.get("access_token", ""))
    if token_resp.get("refresh_token"):
        updated["refresh_token"] = str(token_resp["refresh_token"])
    updated["expires_at"] = int(time.time()) + max(60, expires_in - 60)
    return updated


def oauth_secret_key(account_secret_key: str) -> str:
    return f"oauth2:{account_secret_key}"


def save_oauth_bundle(
    account_secret_key: str,
    bundle: Dict[str, Any],
    config_dir: Path,
    *,
    vault_passphrase: Optional[str] = None,
) -> str:
    """Save OAuth2 token bundle into OS keyring (or encrypted vault if no keyring)."""
    payload = json.dumps(bundle)
    key = oauth_secret_key(account_secret_key)
    backend = detect_os_keyring_backend()
    if backend and not vault_passphrase:
        return store_keyring_secret(key, payload, config_dir)
    if not vault_passphrase:
        raise OAuthError("Vault passphrase is required when no OS keyring is available.")
    store_vault_secret(key, payload, vault_passphrase, config_dir)
    return "encrypted-vault"


def load_oauth_bundle(
    account_secret_key: str,
    config_dir: Path,
    *,
    vault_passphrase: Optional[str] = None,
    allow_prompt: bool = True,
) -> Optional[Dict[str, Any]]:
    """Load stored OAuth2 bundle from OS keyring or encrypted vault."""
    key = oauth_secret_key(account_secret_key)
    raw: Optional[str] = None
    try:
        raw = get_keyring_secret(key, config_dir)
    except SecretStoreError:
        raw = None
    if not raw:
        try:
            raw = get_vault_secret(key, config_dir, passphrase=vault_passphrase, allow_prompt=allow_prompt)
        except SecretStoreError as exc:
            raise OAuthError(str(exc)) from exc
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError as exc:
        raise OAuthError("Stored OAuth2 token bundle is corrupted. Re-run `tmail oauth login`.") from exc


def get_valid_access_token(
    account_secret_key: str,
    config_dir: Path,
    *,
    vault_passphrase: Optional[str] = None,
    allow_prompt: bool = True,
) -> str:
    """Return a valid OAuth2 access token, auto-refreshing and re-saving if expired."""
    bundle = load_oauth_bundle(
        account_secret_key,
        config_dir,
        vault_passphrase=vault_passphrase,
        allow_prompt=allow_prompt,
    )
    if not bundle:
        raise OAuthError("No OAuth2 token stored for this account. Run `tmail oauth login`.")

    now = int(time.time())
    access_token = str(bundle.get("access_token", ""))
    expires_at = int(bundle.get("expires_at", 0))
    if access_token and now < expires_at:
        return access_token

    refreshed = refresh_oauth_token(bundle)
    try:
        save_oauth_bundle(account_secret_key, refreshed, config_dir, vault_passphrase=vault_passphrase)
    except (OAuthError, SecretStoreError):
        pass
    return str(refreshed["access_token"])
