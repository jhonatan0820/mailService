import base64
import binascii
import json
import logging
import re
from http.server import BaseHTTPRequestHandler

from mail_service.services.errors import DeliveryError, IntegrationError, InvalidTokenError


EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}$"
)
CLIENT_ID_PATTERN = re.compile(r"^[a-fA-F0-9-]{16,64}$")
MAX_REQUEST_BYTES = 36_000_000
MAX_ATTACHMENT_BYTES = 24 * 1024 * 1024
MAX_ATTACHMENT_COUNT = 10
logger = logging.getLogger(__name__)


def create_handler(settings, token_service, email_service, quota_service):
    class MailHttpController(BaseHTTPRequestHandler):
        server_version = "MailService/1.0"

        def log_request(self, code="-", size="-"):
            logger.info("HTTP request completed status=%s", code)

        def log_message(self, format, *args):
            # BaseHTTPRequestHandler's default log includes the client's IP
            # and request line. Keep access logs free of those values.
            return

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _client_identity(self):
            # Use the address appended by the trusted edge proxy.
            forwarded_values = self.headers.get("X-Forwarded-For", "").split(",")
            ip = forwarded_values[-1].strip() if forwarded_values else ""
            ip = ip or (self.client_address[0] if self.client_address else "unknown")
            client_id = self.headers.get("X-Client-Id", "").strip()
            if not CLIENT_ID_PATTERN.fullmatch(client_id):
                return None, None
            return ip[:128], client_id

        def _read_json(self):
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise RequestError(400, "Content-Length inválido") from error
            if content_length < 1 or content_length > MAX_REQUEST_BYTES:
                raise RequestError(413, "El cuerpo supera el máximo permitido de 36 MB")
            try:
                payload = json.loads(self.rfile.read(content_length))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise RequestError(400, "JSON inválido") from error
            if not isinstance(payload, dict):
                raise RequestError(400, "JSON inválido")
            return payload

        def do_GET(self):
            if self.path == "/health":
                return self._json(200, {
                    "status": "ok",
                    "provider": "resend",
                    "configured": bool(settings.resend_api_key),
                    "tokenServiceConfigured": bool(settings.token_service_api_token),
                    "from": settings.resend_from,
                })
            if self.path == "/api/quota":
                ip, client_id = self._client_identity()
                if not client_id:
                    return self._json(400, {"error": "Falta un identificador de equipo válido"})
                quota = quota_service.get_quota(ip, client_id)
                quota["clientIp"] = ip
                return self._json(200, quota)
            if self.path in ("/", "/index.html"):
                return self._static_index()
            return self._json(404, {"error": "No encontrado"})

        def do_POST(self):
            if self.path not in ("/api/send-frontend", "/api/send-backend"):
                return self._json(404, {"error": "No encontrado"})
            backend_request = self.path == "/api/send-backend"
            backend_token = self._backend_token() if backend_request else None
            if backend_request and not backend_token:
                logger.warning("Backend email request rejected: missing TokenService token")
                return self._json(401, {"error": "Envía el token de TokenService en Authorization: Bearer"})
            try:
                payload = self._read_json()
                if backend_request:
                    return self._send_backend_email(payload, backend_token)
                if "recipients" in payload:
                    return self._send_bulk(payload)
                return self._send_email(payload)
            except RequestError as error:
                return self._json(error.status, {"error": str(error)})

        def _backend_token(self):
            scheme, separator, supplied_token = self.headers.get("Authorization", "").partition(" ")
            if not separator or scheme.casefold() != "bearer":
                return None
            token = supplied_token.strip()
            return token if token and len(token) <= 8192 else None

        def _send_backend_email(self, payload, token):
            bulk = "recipients" in payload
            recipients = self._validate_recipients(payload) if bulk else None
            recipient = None if bulk else payload.get("to")
            _, subject, text, html, attachments = self._validate_message(
                payload,
                recipients[0] if bulk else recipient,
            )
            if not settings.token_service_api_token or not email_service.configured:
                logger.error("Backend send rejected: required integration is not configured")
                return self._json(503, {"error": "El servicio de correo no está disponible"})
            try:
                logger.info("Authenticated backend email request started recipients=%s", len(recipients) if bulk else 1)
                token_service.validate(token)
            except InvalidTokenError:
                logger.warning("Backend email rejected: supplied TokenService token is invalid or inactive")
                return self._json(401, {"error": "El token de TokenService no es válido o está inactivo"})
            except IntegrationError as error:
                logger.error("Backend send stopped during TokenService validation: %s", error)
                return self._json(502, {"error": "No se pudo preparar el envío"})
            if bulk:
                result = email_service.send_many(recipients, subject, text, html, attachments)
                logger.info(
                    "Authenticated backend bulk send completed requested=%s sent=%s failed=%s; daily frontend quota unchanged",
                    len(recipients), result["sent"], result["failed"],
                )
                return self._json(200, {
                    "ok": result["failed"] == 0,
                    "requested": len(recipients),
                    **result,
                })
            try:
                message_id = email_service.send(recipient, subject, text, html, attachments)
                logger.info("Authenticated backend email accepted by Resend; daily frontend quota unchanged")
                return self._json(200, {"ok": True, "id": message_id})
            except DeliveryError as error:
                logger.error("Authenticated backend email failed: %s", error)
                return self._json(502, {"error": "No se pudo enviar el correo"})

        def _send_bulk(self, payload):
            ip, client_id = self._client_identity()
            if not client_id:
                return self._json(400, {"error": "Falta un identificador de equipo válido"})
            normalized = self._validate_recipients(payload)

            _, subject, text, html, attachments = self._validate_message(payload, normalized[0])
            quota = quota_service.get_quota(ip, client_id)
            available = len(normalized) if quota["exempt"] else min(len(normalized), quota["remaining"])
            if available == 0:
                return self._json(200, {
                    "ok": False,
                    "requested": len(normalized),
                    "sent": 0,
                    "failed": 0,
                    "skipped": len(normalized),
                    "limitReached": True,
                })
            if not settings.token_service_api_token or not email_service.configured:
                logger.error("Bulk send rejected: required integration is not configured")
                return self._json(503, {"error": "El servicio de correo no está disponible"})
            try:
                logger.info("Bulk send authorization started recipients=%s", len(normalized))
                generic_token = token_service.generate()
                token_service.validate(generic_token)
            except (InvalidTokenError, IntegrationError) as error:
                logger.error("Bulk send stopped during token flow: %s", error)
                return self._json(502, {"error": "No se pudo preparar el envío"})

            if not quota_service.consume_sends(ip, client_id, available):
                current_quota = quota_service.get_quota(ip, client_id)
                available = min(len(normalized), current_quota["remaining"] or 0)
                if available == 0 or not quota_service.consume_sends(ip, client_id, available):
                    return self._json(200, {
                        "ok": False,
                        "requested": len(normalized),
                        "sent": 0,
                        "failed": 0,
                        "skipped": len(normalized),
                        "limitReached": True,
                    })
            result = email_service.send_many(normalized[:available], subject, text, html, attachments)
            sent, failed = result["sent"], result["failed"]
            skipped = len(normalized) - available
            logger.info("Bulk send completed requested=%s sent=%s failed=%s skipped=%s", len(normalized), sent, failed, skipped)
            return self._json(200, {
                "ok": failed == 0 and skipped == 0,
                "requested": len(normalized),
                "sent": sent,
                "failed": failed,
                "skipped": skipped,
                "limitReached": skipped > 0,
            })

        @staticmethod
        def _validate_recipients(payload):
            recipients = payload.get("recipients")
            if not isinstance(recipients, list) or not recipients:
                raise RequestError(400, "Carga al menos un correo válido")
            normalized = []
            seen = set()
            for value in recipients:
                if not isinstance(value, str):
                    raise RequestError(400, "La lista contiene un correo inválido")
                address = value.strip()
                local, separator, _ = address.rpartition("@")
                if (
                    not separator or len(address) > 254 or len(local) > 64
                    or local.startswith(".") or local.endswith(".") or ".." in local
                    or not EMAIL_PATTERN.fullmatch(address)
                ):
                    raise RequestError(400, "La lista contiene un correo inválido")
                key = address.casefold()
                if key not in seen:
                    normalized.append(address)
                    seen.add(key)
            if not normalized:
                raise RequestError(400, "Carga al menos un correo válido")
            return normalized

        def _send_email(self, payload):
            ip, client_id = self._client_identity()
            if not client_id:
                return self._json(400, {"error": "Falta un identificador de equipo válido"})
            recipient, subject, text, html, attachments = self._validate_message(payload)
            quota = quota_service.get_quota(ip, client_id)
            logger.info(
                "Revisión del límite diario: exenta=%s usados=%s máximo=%s restantes=%s",
                quota["exempt"],
                quota["used"],
                quota["limit"],
                "ilimitados" if quota["exempt"] else quota["remaining"],
            )
            if not quota["exempt"] and quota["remaining"] <= 0:
                logger.warning("Envío detenido: se alcanzó el límite diario")
                return self._json(429, {
                    "error": "Se alcanzó el límite diario de envíos para esta IP o equipo",
                    **quota,
                })
            if not settings.token_service_api_token:
                logger.error("Mail send rejected: TokenService integration is not configured")
                return self._json(503, {"error": "La integración con TokenService no está configurada"})
            if not email_service.configured:
                logger.error("Mail send rejected: Resend integration is not configured")
                return self._json(503, {"error": "RESEND_API_KEY no está configurada"})
            try:
                logger.info("Mail send flow started: generating authorization token")
                generic_token = token_service.generate()
                logger.info("Authorization token generated; validating before email delivery")
                token_service.validate(generic_token)
                logger.info("Authorization token is active; email delivery may proceed")
            except InvalidTokenError:
                logger.warning("Mail send stopped: generated token is invalid or inactive")
                return self._json(502, {"error": "No se pudo preparar el envío"})
            except IntegrationError as error:
                logger.error("Mail send stopped during token flow: %s", error)
                return self._json(502, {"error": "No se pudo preparar el envío"})
            if not quota_service.consume_send(ip, client_id):
                logger.warning("Envío detenido: otro envío alcanzó el límite diario")
                return self._json(429, {
                    "error": "Se alcanzó el límite diario de envíos para esta IP o equipo",
                    **quota_service.get_quota(ip, client_id),
                })
            if not quota["exempt"]:
                logger.info("Intento diario registrado")
            else:
                logger.info("Intento exento del límite diario")
            try:
                logger.info("Sending authorized email through Resend")
                message_id = email_service.send(recipient, subject, text, html, attachments)
                logger.info("Resend accepted the authorized email")
                return self._json(200, {"ok": True, "id": message_id})
            except DeliveryError as error:
                logger.error("Resend rejected or could not deliver the email")
                return self._json(502, {"error": "No se pudo enviar el correo"})

        @staticmethod
        def _validate_message(payload, recipient_override=None):
            recipient = recipient_override if recipient_override is not None else payload.get("to")
            subject = payload.get("subject")
            text = payload.get("text", "")
            html = payload.get("html", "")
            raw_attachments = payload.get("attachments", [])
            if not all(isinstance(value, str) for value in (recipient, subject, text, html)):
                raise RequestError(400, "Los campos del mensaje deben ser cadenas de texto")
            recipient, subject = recipient.strip(), subject.strip()
            local, separator, _ = recipient.rpartition("@")
            if (
                not separator
                or len(recipient) > 254
                or len(local) > 64
                or local.startswith(".")
                or local.endswith(".")
                or ".." in local
                or not EMAIL_PATTERN.fullmatch(recipient)
            ):
                raise RequestError(400, "Ingresa una dirección de correo válida")
            if (
                not subject
                or len(subject) > 200
                or any(ord(char) < 32 or ord(char) == 127 for char in subject)
            ):
                raise RequestError(400, "El asunto es obligatorio y debe tener hasta 200 caracteres")
            if len(html) + len(text) > 100_000:
                raise RequestError(413, "El mensaje supera 100 KB")
            if not isinstance(raw_attachments, list):
                raise RequestError(400, "Adjuntos debe ser una lista")
            if len(raw_attachments) > MAX_ATTACHMENT_COUNT:
                raise RequestError(413, f"Se permiten hasta {MAX_ATTACHMENT_COUNT} archivos por correo")
            attachments = []
            total_attachment_bytes = 0
            for item in raw_attachments:
                if not isinstance(item, dict):
                    raise RequestError(400, "Formato de adjunto inválido")
                filename = item.get("filename")
                content = item.get("content")
                content_type = item.get("contentType", "application/octet-stream")
                if not isinstance(filename, str) or not filename.strip() or len(filename) > 255:
                    raise RequestError(400, "Cada archivo debe tener un nombre válido")
                filename = filename.strip()
                if "/" in filename or "\\" in filename or any(ord(char) < 32 for char in filename):
                    raise RequestError(400, "El nombre del archivo contiene caracteres no permitidos")
                if not isinstance(content, str) or not isinstance(content_type, str):
                    raise RequestError(400, "El contenido o tipo de archivo es inválido")
                if len(content_type) > 128 or "\r" in content_type or "\n" in content_type:
                    raise RequestError(400, "El tipo de archivo es inválido")
                try:
                    decoded = base64.b64decode(content, validate=True)
                except (binascii.Error, ValueError) as error:
                    raise RequestError(400, f"El archivo {filename} no tiene contenido Base64 válido") from error
                total_attachment_bytes += len(decoded)
                if total_attachment_bytes > MAX_ATTACHMENT_BYTES:
                    raise RequestError(413, "Los adjuntos superan el límite total de 24 MB")
                attachments.append({
                    "filename": filename,
                    "content": content,
                    "content_type": content_type,
                })
            if not text and not html and not attachments:
                raise RequestError(400, "El mensaje requiere texto, HTML o al menos un archivo")
            return recipient, subject, text, html, attachments

        def _static_index(self):
            try:
                body = (settings.static_dir / "index.html").read_bytes()
            except OSError:
                return self._json(500, {"error": "La interfaz web no está disponible"})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            # Default access logs omit headers and request bodies, including tokens.
            super().log_message(fmt, *args)

    return MailHttpController


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
