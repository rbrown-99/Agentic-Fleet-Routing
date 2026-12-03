from __future__ import annotations

import logging
import os


def configure_telemetry(service_name: str) -> bool:
    connection_string = (
        os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
        or os.getenv("APPINSIGHTS_CONNECTION_STRING")
        or ""
    ).strip()
    if not connection_string:
        return False
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
    except ImportError:
        logging.getLogger(__name__).warning(
            "Application Insights is configured but azure-monitor-opentelemetry "
            "is not installed"
        )
        return False
    configure_azure_monitor(
        connection_string=connection_string,
        logger_name="fleetrouting",
    )
    return True