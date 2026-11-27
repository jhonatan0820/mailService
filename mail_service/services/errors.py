class IntegrationError(Exception):
    """Raised when a downstream service is unavailable or returns an invalid response."""


class InvalidTokenError(Exception):
    """Raised when TokenService rejects or expires a client token."""


class DeliveryError(Exception):
    """Raised when the email provider rejects or cannot deliver a message."""
