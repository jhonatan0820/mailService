from datetime import datetime
import ipaddress
from zoneinfo import ZoneInfo

from mail_service.repositories.quota_repository import QuotaRepository


class QuotaService:
    """Applies per-day IP and device limits, including configured exemptions."""

    def __init__(
        self,
        repository: QuotaRepository,
        limit: int = 3,
        exempt_ips: tuple[str, ...] = (),
        timezone_name: str = "America/Bogota",
    ):
        self.repository = repository
        self.limit = limit
        self.timezone = ZoneInfo(timezone_name)
        self.exempt_networks = tuple(
            ipaddress.ip_network(value.strip(), strict=False)
            for value in exempt_ips
            if value.strip()
        )

    def get_quota(self, ip: str, client_id: str) -> dict:
        usage_date = self._usage_date()
        if self._is_exempt(ip):
            return {
                "date": usage_date,
                "limit": self.limit,
                "used": 0,
                "remaining": None,
                "exempt": True,
            }
        usage = self.repository.get_daily_usage(ip, client_id, usage_date)
        used = max(usage["ip"], usage["device"])
        return {
            "date": usage_date,
            "limit": self.limit,
            "ipUsed": usage["ip"],
            "deviceUsed": usage["device"],
            "used": used,
            "remaining": max(0, self.limit - used),
            "exempt": False,
        }

    def consume_send(self, ip: str, client_id: str) -> bool:
        return self.consume_sends(ip, client_id, 1)

    def consume_sends(self, ip: str, client_id: str, count: int) -> bool:
        if self._is_exempt(ip):
            return True
        return self.repository.consume_daily_use(
            ip,
            client_id,
            self._usage_date(),
            self.limit,
            count,
        )

    def _is_exempt(self, client_ip: str) -> bool:
        try:
            address = ipaddress.ip_address(client_ip)
        except ValueError:
            return False
        return any(
            address.version == network.version and address in network
            for network in self.exempt_networks
        )

    def _usage_date(self) -> str:
        return datetime.now(self.timezone).date().isoformat()
