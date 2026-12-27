# Validates approved model destinations and reconstructs a saved target with its protected key.

from ipaddress import ip_address

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import HttpUrl, SecretStr

from .errors import DependencyError
from .model_runtime import ModelProtocol, ModelPurpose, ModelTarget, default_target
from .models import ModelConnection
from .settings import Settings


def normalize_url(url: HttpUrl) -> str:
    """Canonicalize the parsed URL, preserving an explicit base path."""
    return str(url).rstrip("/")


def approved_url(
    url: HttpUrl, settings: Settings, purpose: ModelPurpose, protocol: ModelProtocol = "ollama",
) -> bool:
    """Require an exact approved base, with DNS destinations limited to HTTPS OpenAI chat."""
    if protocol == "openai" and purpose != "chat":
        raise HTTPException(422, "model_protocol_not_allowed")
    base = normalize_url(url)
    allowed = {normalize_url(item) for item in settings.model_connection_allowlist}
    allowed.add(normalize_url(default_target(settings, purpose).base_url))
    if (base not in allowed or len(base) > 2048
            or any(value is not None for value in (url.username, url.password, url.query, url.fragment))):
        raise HTTPException(422, "model_url_not_allowed")
    try:
        address = ip_address((url.host or "").strip("[]"))
    except ValueError:
        if purpose == "chat" and protocol == "openai" and url.scheme == "https":
            return False
        raise HTTPException(422, "model_url_not_allowed") from None
    private_tls = address.is_private and url.scheme == "https" and not (
        address.is_unspecified or address.is_link_local or address.is_multicast or address.is_reserved
    )
    if not (address.is_loopback or private_tls):
        raise HTTPException(422, "model_url_not_allowed")
    return address.is_loopback


def key_cipher(settings: Settings, version: str) -> Fernet:
    """Load a Fernet key by its version without exposing its value."""
    secret = settings.model_fernet_keys.get(version)
    if not secret or not 1 <= len(version) <= 64:
        raise DependencyError("model_key_encryption_unavailable")
    try:
        return Fernet(secret.get_secret_value())
    except (TypeError, ValueError):
        raise DependencyError("model_key_encryption_unavailable") from None


def saved_target(settings: Settings, purpose: ModelPurpose, row: ModelConnection | None) -> ModelTarget:
    """Validate the destination again and decrypt only the key for the selected connection."""
    if row is None:
        return default_target(settings, purpose)
    url = HttpUrl(row.base_url)
    protocol: ModelProtocol = "openai" if row.protocol == "openai" else "ollama"
    local = approved_url(url, settings, purpose, protocol)
    key = None
    if row.key_ciphertext:
        cipher = key_cipher(settings, row.key_version or "")
        try:
            key = SecretStr(cipher.decrypt(row.key_ciphertext.encode()).decode())
        except (InvalidToken, UnicodeError):
            raise DependencyError("model_key_decryption_failed") from None
    if not local and key is None:
        raise DependencyError("model_key_required")
    return ModelTarget(url, row.model, key, protocol)
