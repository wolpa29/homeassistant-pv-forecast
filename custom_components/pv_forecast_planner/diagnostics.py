# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Share operational state without coordinates, device identifiers or paths."""

from . import const as c
from .coordinator import PvEntry


async def async_get_config_entry_diagnostics(hass, entry: PvEntry) -> dict:
    target = entry.runtime_data
    return {
        "forecast_status": target.status,
        "array_count": len(target.arrays),
        "arrays": [
            {
                "forecast_status": a.status,
                "sample_model": a.peak > 0 and a.array_id not in target.learning.plants,
                "adaptive": a.array_id in target.learning.plants,
                "point_count": len(a.series),
            }
            for a in target.arrays.values()
        ],
        "forecast_days": target.config.forecast_days,
        "sample_model": target.cfg[c.CONF_MODEL_DIR] == c.SAMPLE_MODEL,
        "refresh_hours": target.cfg[c.CONF_REFRESH],
        "last_request_succeeded": target.last_update_success
        if target.last_attempt
        else None,
        "generated_at": target.data.generated_at.isoformat() if target.data else None,
        "point_count": len(target.series),
        "coverage_end": target.view.end.isoformat() if target.view else None,
    }
