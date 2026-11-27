from http.server import ThreadingHTTPServer
import logging
import os
from pathlib import Path
import sys
import httpx


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mail_service.config import Settings
from mail_service.controllers.http_controller import create_handler
from mail_service.repositories.quota_repository import QuotaRepository
from mail_service.services.email_service import EmailService
from mail_service.services.quota_service import QuotaService
from mail_service.services.token_service import TokenService


def create_application(settings: Settings, http_client: httpx.Client):
    quota_repository = QuotaRepository(settings.rate_limit_db)
    quota_service = QuotaService(
        quota_repository,
        settings.max_uses,
        settings.exempt_ips,
        settings.rate_limit_timezone,
    )
    token_service = TokenService(
        settings.token_service_url,
        settings.token_service_api_token,
        settings.encrypt_service_url,
        http_client,
    )
    email_service = EmailService(settings.resend_api_key, settings.resend_from, http_client)
    handler = create_handler(settings, token_service, email_service, quota_service)
    return ThreadingHTTPServer(("0.0.0.0", settings.port), handler)


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = Settings.from_environment()
    with httpx.Client(
        headers={"Accept": "application/json", "User-Agent": "MailService/1.0"},
        limits=httpx.Limits(
            max_connections=20,
            max_keepalive_connections=10,
            keepalive_expiry=30,
        ),
    ) as http_client:
        server = create_application(settings, http_client)
        secrets_path = os.getenv("SECRETS_FILE", "application-secrets.yml")
        logging.getLogger(__name__).info(
            "Secrets loaded from %s; Resend and TokenService credentials are configured",
            secrets_path,
        )
        print(f"Mail Service listening on port {settings.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
