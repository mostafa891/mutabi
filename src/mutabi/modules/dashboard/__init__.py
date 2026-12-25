"""
Mutabi Dashboard Module.
Weighted morning activity cockpit and executive dashboard for sales and support teams.
"""

from mutabi.modules.dashboard.service import (
    DashboardService,
    dashboard_service,
    get_scoped_dashboard_metrics,
)

__all__ = [
    "DashboardService",
    "dashboard_service",
    "get_scoped_dashboard_metrics",
]
