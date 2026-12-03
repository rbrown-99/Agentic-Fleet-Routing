from __future__ import annotations

import logging
import os
from collections.abc import Callable


log = logging.getLogger(__name__)
_configured = False


def _load_configure() -> Callable[..., None]:
    from azure.monitor.opentelemetry import configure_azure_monitor

    return configure_azure_monitor


def configure_telemetry(service_name: str) -> bool:
    global _configured
    if _configured:
        return True
    connection_string = (
        os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
        or os.getenv("APPINSIGHTS_CONNECTION_STRING")
        or ""
    ).strip()
    if not connection_string:
        return False
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    try:
        configure_azure_monitor = _load_configure()
        configure_azure_monitor(
            connection_string=connection_string,
            logger_name="fleetrouting",
        )
    except ImportError:
        log.warning(
            "Application Insights is configured but azure-monitor-opentelemetry "
            "is not installed"
        )
        return False
    _configured = True
    log.info("Azure Monitor telemetry enabled for %s", service_name)
    return True