from dataclasses import dataclass
import os
from pathlib import Path

import yaml


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _read_secrets(path: Path) -> dict:
    if not path.is_file():
        raise RuntimeError(f"No se encontró el archivo de secretos configurado: {path}")
    with path.open("r", encoding="utf-8") as secret_file:
        value = yaml.safe_load(secret_file) or {}
    if not isinstance(value, dict):
        raise RuntimeError("application-secrets.yml debe contener un objeto YAML")
    return value


def _value(secrets: dict, section: str, key: str, default=""):
    section_data = secrets.get(section, {})
    configured = section_data.get(key, "") if isinstance(section_data, dict) else ""
    return configured if configured not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    port: int
    resend_api_key: str
    resend_from: str
    token_service_url: str
    token_service_api_token: str
    encrypt_service_url: str
    rate_limit_db: Path
    static_dir: Path
    max_uses: int = 3
    exempt_ips: tuple[str, ...] = ()
    rate_limit_timezone: str = "America/Bogota"

    @classmethod
    def from_environment(cls) -> "Settings":
        secrets_path = Path(os.getenv(
            "SECRETS_FILE", str(PROJECT_ROOT / "application-secrets.yml")
        ))
        secrets = _read_secrets(secrets_path)
        database_path = Path(_value(
            secrets, "rate-limit", "database", "data/limits.sqlite3"
        ))
        if not database_path.is_absolute():
            database_path = PROJECT_ROOT / database_path
        exempt_ips = _value(secrets, "rate-limit", "exempt-ips", [])
        if not isinstance(exempt_ips, list) or not all(isinstance(ip, str) for ip in exempt_ips):
            raise RuntimeError("rate-limit.exempt-ips debe ser una lista de IP o redes CIDR")
        resend_api_key = str(_value(secrets, "resend", "api-key")).strip()
        token_service_api_token = str(_value(secrets, "token-service", "api-token")).strip()
        if not resend_api_key:
            raise RuntimeError(f"Falta resend.api-key en el archivo de secretos: {secrets_path}")
        if not token_service_api_token:
            raise RuntimeError(f"Falta token-service.api-token en el archivo de secretos: {secrets_path}")
        return cls(
            port=int(_value(secrets, "server", "port", 8080)),
            resend_api_key=resend_api_key,
            resend_from=str(_value(
                secrets, "resend", "from", "Inventario <onboarding@resend.dev>"
            )).strip(),
            token_service_url=str(_value(
                secrets, "token-service", "url", "https://tokenservice.dotacioneszambrano.com"
            )).rstrip("/"),
            token_service_api_token=token_service_api_token,
            encrypt_service_url=str(_value(
                secrets, "encrypt-service", "url", "https://encryptService.dotacioneszambrano.com"
            )).rstrip("/"),
            rate_limit_db=database_path,
            static_dir=PROJECT_ROOT / "static",
            max_uses=int(_value(secrets, "rate-limit", "max-uses", 3)),
            exempt_ips=tuple(exempt_ips),
            rate_limit_timezone=str(_value(
                secrets, "rate-limit", "timezone", "America/Bogota"
            )),
        )
