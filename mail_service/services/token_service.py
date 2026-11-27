import json
import logging
import uuid

import httpx

from mail_service.services.errors import IntegrationError, InvalidTokenError


logger = logging.getLogger(__name__)


class TokenService:
    """Coordinates encrypted token issuance and validation with shared services."""

    def __init__(
        self,
        token_service_url: str,
        api_token: str,
        encrypt_service_url: str,
        http_client: httpx.Client,
    ):
        self.token_service_url = token_service_url.rstrip("/")
        self.api_token = api_token
        self.encrypt_service_url = encrypt_service_url.rstrip("/")
        self.http_client = http_client

    def generate(self) -> str:
        logger.info("Preparing generic authorization payload")
        payload = {
            "purpose": "mail-service",
            "nonce": str(uuid.uuid4()),
        }
        encrypted_payload = self._encrypt_service("encrypt", {"data": payload})
        ciphertext = encrypted_payload.get("data") if isinstance(encrypted_payload, dict) else None
        if not isinstance(ciphertext, str):
            raise IntegrationError("EncryptService devolvió una respuesta inválida")
        logger.info("Generic authorization payload encrypted; requesting TokenService generation")
        result = self._token_service("generate", {"data": ciphertext})
        token = result.get("data") if isinstance(result, dict) else None
        if not isinstance(token, str):
            raise IntegrationError("TokenService devolvió una respuesta inválida")
        logger.info("TokenService generation completed")
        return token

    def validate(self, token: str) -> None:
        logger.info("Requesting TokenService validation")
        result = self._token_service("validate", {"data": token})
        if not isinstance(result, dict):
            raise IntegrationError("TokenService devolvió una respuesta de validación inválida")
        if result.get("data") != "ACTIVO":
            logger.warning("TokenService validation returned a non-active status")
            raise InvalidTokenError("Token inválido, vencido o desactivado")
        logger.info("TokenService validation completed with active status")

    def _token_service(self, action: str, payload: dict) -> dict:
        if not self.api_token:
            raise IntegrationError("La integración con TokenService no está configurada")
        # TokenService's filter decrypts the entire request body before the
        # controller reads its DataRequest. Encrypt that outer body separately
        # from the inner payload/token ciphertext.
        encrypted_body = self._encrypt_service("encrypt", {"data": payload})
        ciphertext = encrypted_body.get("data") if isinstance(encrypted_body, dict) else None
        if not isinstance(ciphertext, str):
            raise IntegrationError("EncryptService devolvió una envoltura de solicitud inválida")
        encrypted_response = self._request_json(
            f"{self.token_service_url}/tokenService/{action}",
            {"data": ciphertext},
            "TokenService",
            headers={"X-Encrypt-Token": self.api_token},
        )
        response_ciphertext = encrypted_response.get("data")
        if not isinstance(response_ciphertext, str):
            raise IntegrationError("TokenService devolvió una respuesta cifrada inválida")
        response = self._encrypt_service("decrypt", {"data": response_ciphertext})
        if not isinstance(response, dict):
            raise IntegrationError("EncryptService devolvió una respuesta descifrada inválida")
        # EncryptService's decrypt endpoint wraps its plaintext as
        # {"data": <decrypted JSON>}; unwrap that DTO to get TokenService's
        # own DataResponse, such as {"data": "<token>"} or {"data": "ACTIVO"}.
        token_service_response = response.get("data")
        if not isinstance(token_service_response, dict):
            raise IntegrationError("La respuesta descifrada de TokenService no tiene el formato esperado")
        logger.info("TokenService action=%s response decrypted", action)
        return token_service_response

    def _encrypt_service(self, action: str, payload: dict) -> dict:
        logger.info("Calling EncryptService action=%s", action)
        return self._request_json(
            f"{self.encrypt_service_url}/api/crypto/{action}",
            payload,
            "EncryptService",
        )

    def _request_json(
        self,
        url: str,
        payload: dict,
        service_name: str,
        headers: dict | None = None,
    ) -> dict:
        try:
            response = self.http_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=15,
            )
            response.raise_for_status()
            value = response.json()
        except httpx.HTTPStatusError as error:
            response = error.response
            response_headers = response.headers
            diagnostics = {
                "server": response_headers.get("Server"),
                "via": response_headers.get("Via"),
                "cf_ray": response_headers.get("CF-Ray"),
                "request_id": response_headers.get("X-Request-Id") or response_headers.get("X-Correlation-Id"),
            }
            diagnostic_text = "; ".join(
                f"{name}={value[:160]}"
                for name, value in diagnostics.items()
                if value
            ) or "no proxy identifiers provided"
            logger.error(
                "%s returned HTTP %d (%s)",
                service_name,
                response.status_code,
                diagnostic_text,
            )
            raise IntegrationError(
                f"{service_name} rechazó la solicitud "
                f"(HTTP {response.status_code}; {diagnostic_text})"
            ) from error
        except httpx.RequestError as error:
            logger.error("Communication with %s failed (%s)", service_name, type(error).__name__)
            raise IntegrationError(f"No se pudo comunicar con {service_name}") from error
        except json.JSONDecodeError as error:
            logger.error("%s returned invalid JSON", service_name)
            raise IntegrationError(f"{service_name} devolvió una respuesta inválida") from error
        if not isinstance(value, dict):
            logger.error("%s returned an invalid JSON object", service_name)
            raise IntegrationError(f"{service_name} devolvió una respuesta inválida")
        logger.info("%s request completed HTTP %d", service_name, response.status_code)
        return value
