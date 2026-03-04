"""Factory monitoring with anomaly detection and alerting.

Takes periodic snapshots of factory state, detects anomalies
(production stalled, power deficit, new bottlenecks), and maintains
a time-series history for trend analysis.
"""

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

import sys
from pathlib import Path

# Ensure mcp_server is importable
_src_path = str(Path(__file__).parent.parent)
if _src_path not in sys.path:
    sys.path.insert(0, _src_path)

from mcp_server.models.factory_state import FactoryState, PlanetState

logger = logging.getLogger(__name__)


class AlertSeverity(Enum):
    """Alert severity levels."""
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertCategory(Enum):
    """Alert categories."""
    PRODUCTION = "production"
    POWER = "power"
    LOGISTICS = "logistics"
    EFFICIENCY = "efficiency"


@dataclass
class Alert:
    """A factory alert triggered by anomaly detection."""
    id: str
    severity: AlertSeverity
    category: AlertCategory
    title: str
    description: str
    planet_id: Optional[int] = None
    item_name: Optional[str] = None
    metric_value: float = 0.0
    threshold: float = 0.0
    timestamp: float = field(default_factory=time.time)
    resolved: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "id": self.id,
            "severity": self.severity.value,
            "category": self.category.value,
            "title": self.title,
            "description": self.description,
            "planet_id": self.planet_id,
            "item_name": self.item_name,
            "metric_value": round(self.metric_value, 2),
            "threshold": round(self.threshold, 2),
            "timestamp": self.timestamp,
            "resolved": self.resolved,
        }


@dataclass
class FactorySnapshot:
    """A point-in-time snapshot of factory KPIs."""
    timestamp: float
    total_production_rate: float  # items/min across all items
    total_consumption_rate: float
    total_power_generation_mw: float
    total_power_consumption_mw: float
    power_surplus_mw: float
    assembler_count: int
    starved_assembler_count: int
    blocked_assembler_count: int
    efficiency_percent: float  # average assembler efficiency
    planet_count: int

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "timestamp": self.timestamp,
            "total_production_rate": round(self.total_production_rate, 2),
            "total_consumption_rate": round(self.total_consumption_rate, 2),
            "total_power_generation_mw": round(self.total_power_generation_mw, 2),
            "total_power_consumption_mw": round(self.total_power_consumption_mw, 2),
            "power_surplus_mw": round(self.power_surplus_mw, 2),
            "assembler_count": self.assembler_count,
            "starved_assembler_count": self.starved_assembler_count,
            "blocked_assembler_count": self.blocked_assembler_count,
            "efficiency_percent": round(self.efficiency_percent, 1),
            "planet_count": self.planet_count,
        }


class FactoryMonitor:
    """Monitors factory state and detects anomalies.

    Features:
    - Takes periodic snapshots of factory state
    - Detects anomalies (production stalled, power deficit, new bottleneck)
    - Maintains a time-series history (in-memory, last N snapshots)
    - Emits alerts when KPIs cross thresholds

    Thresholds (configurable):
    - Power deficit: surplus < 0 MW
    - Low power margin: surplus < 10% of consumption
    - High starvation: >20% of assemblers starved
    - High blocking: >20% of assemblers blocked
    - Production drop: >30% drop from moving average
    - Low efficiency: average efficiency < 70%
    """

    DEFAULT_THRESHOLDS = {
        "power_deficit_mw": 0.0,           # Alert when surplus drops below this
        "power_margin_percent": 10.0,      # Alert when surplus < X% of consumption
        "starvation_percent": 20.0,        # Alert when >X% assemblers starved
        "blocking_percent": 20.0,          # Alert when >X% assemblers blocked
        "production_drop_percent": 30.0,   # Alert when production drops >X% from avg
        "min_efficiency_percent": 70.0,    # Alert when avg efficiency < X%
    }

    def __init__(
        self,
        max_history: int = 100,
        thresholds: Optional[Dict[str, float]] = None,
    ) -> None:
        """Initialize the factory monitor.

        Args:
            max_history: Maximum number of snapshots to keep in history.
            thresholds: Custom alert thresholds (merged with defaults).
        """
        self._history: deque[FactorySnapshot] = deque(maxlen=max_history)
        self._alerts: List[Alert] = []
        self._alert_counter = 0
        self._thresholds = {**self.DEFAULT_THRESHOLDS}
        if thresholds:
            self._thresholds.update(thresholds)

    @property
    def history(self) -> List[FactorySnapshot]:
        """Get snapshot history (oldest first)."""
        return list(self._history)

    @property
    def alerts(self) -> List[Alert]:
        """Get all active (unresolved) alerts."""
        return [a for a in self._alerts if not a.resolved]

    @property
    def all_alerts(self) -> List[Alert]:
        """Get all alerts including resolved."""
        return list(self._alerts)

    def _next_alert_id(self) -> str:
        """Generate next alert ID."""
        self._alert_counter += 1
        return f"alert-{self._alert_counter}"

    def take_snapshot(self, factory_state: FactoryState) -> FactorySnapshot:
        """Take a snapshot of the current factory state.

        Args:
            factory_state: Current factory state to snapshot.

        Returns:
            The captured FactorySnapshot.
        """
        total_production = 0.0
        total_consumption = 0.0
        total_gen = 0.0
        total_con = 0.0
        total_assemblers = 0
        starved_count = 0
        blocked_count = 0
        efficiency_sum = 0.0
        efficiency_count = 0

        for planet in factory_state.planets.values():
            # Production metrics
            for item_name, metrics in planet.production.items():
                total_production += metrics.production_rate
                total_consumption += metrics.consumption_rate

            # Power metrics
            if planet.power:
                total_gen += planet.power.generation_mw
                total_con += planet.power.consumption_mw

            # Assembler metrics
            for asm in planet.assemblers:
                total_assemblers += 1
                if asm.input_starved:
                    starved_count += 1
                if asm.output_blocked:
                    blocked_count += 1
                if asm.theoretical_max > 0:
                    efficiency_sum += asm.efficiency
                    efficiency_count += 1

        avg_efficiency = efficiency_sum / efficiency_count if efficiency_count > 0 else 100.0

        snapshot = FactorySnapshot(
            timestamp=time.time(),
            total_production_rate=total_production,
            total_consumption_rate=total_consumption,
            total_power_generation_mw=total_gen,
            total_power_consumption_mw=total_con,
            power_surplus_mw=total_gen - total_con,
            assembler_count=total_assemblers,
            starved_assembler_count=starved_count,
            blocked_assembler_count=blocked_count,
            efficiency_percent=avg_efficiency,
            planet_count=len(factory_state.planets),
        )

        self._history.append(snapshot)
        return snapshot

    def check_anomalies(self, factory_state: FactoryState) -> List[Alert]:
        """Take a snapshot and check for anomalies.

        Args:
            factory_state: Current factory state.

        Returns:
            List of new alerts triggered by this check.
        """
        snapshot = self.take_snapshot(factory_state)
        new_alerts: List[Alert] = []

        # Check power deficit
        new_alerts.extend(self._check_power(snapshot, factory_state))

        # Check starvation/blocking
        new_alerts.extend(self._check_assembler_health(snapshot))

        # Check production drop
        new_alerts.extend(self._check_production_trend(snapshot))

        # Check efficiency
        new_alerts.extend(self._check_efficiency(snapshot))

        # Auto-resolve alerts that no longer apply
        self._resolve_stale_alerts(snapshot)

        self._alerts.extend(new_alerts)
        return new_alerts

    def _check_power(
        self, snapshot: FactorySnapshot, factory_state: FactoryState
    ) -> List[Alert]:
        """Check for power anomalies."""
        alerts: List[Alert] = []

        if snapshot.power_surplus_mw < self._thresholds["power_deficit_mw"]:
            deficit = abs(snapshot.power_surplus_mw)
            alerts.append(Alert(
                id=self._next_alert_id(),
                severity=AlertSeverity.CRITICAL,
                category=AlertCategory.POWER,
                title="Power deficit detected",
                description=(
                    f"Global power deficit of {deficit:.1f}MW. "
                    f"Generation: {snapshot.total_power_generation_mw:.1f}MW, "
                    f"Consumption: {snapshot.total_power_consumption_mw:.1f}MW."
                ),
                metric_value=snapshot.power_surplus_mw,
                threshold=self._thresholds["power_deficit_mw"],
            ))

        # Check per-planet deficits
        for planet in factory_state.planets.values():
            if planet.power and planet.power.surplus_mw < 0:
                alerts.append(Alert(
                    id=self._next_alert_id(),
                    severity=AlertSeverity.WARNING,
                    category=AlertCategory.POWER,
                    title=f"Planet power deficit",
                    description=(
                        f"Planet {planet.planet_id} ({planet.planet_name or 'unnamed'}) "
                        f"has a power deficit of {abs(planet.power.surplus_mw):.1f}MW."
                    ),
                    planet_id=planet.planet_id,
                    metric_value=planet.power.surplus_mw,
                    threshold=0.0,
                ))

        # Check low power margin
        if snapshot.total_power_consumption_mw > 0:
            margin_pct = (
                snapshot.power_surplus_mw / snapshot.total_power_consumption_mw * 100
            )
            if 0 < margin_pct < self._thresholds["power_margin_percent"]:
                alerts.append(Alert(
                    id=self._next_alert_id(),
                    severity=AlertSeverity.WARNING,
                    category=AlertCategory.POWER,
                    title="Low power margin",
                    description=(
                        f"Power surplus is only {margin_pct:.1f}% of consumption. "
                        f"Consider adding generation before expanding production."
                    ),
                    metric_value=margin_pct,
                    threshold=self._thresholds["power_margin_percent"],
                ))

        return alerts

    def _check_assembler_health(self, snapshot: FactorySnapshot) -> List[Alert]:
        """Check for starvation and blocking anomalies."""
        alerts: List[Alert] = []

        if snapshot.assembler_count == 0:
            return alerts

        starvation_pct = (
            snapshot.starved_assembler_count / snapshot.assembler_count * 100
        )
        blocking_pct = (
            snapshot.blocked_assembler_count / snapshot.assembler_count * 100
        )

        if starvation_pct > self._thresholds["starvation_percent"]:
            alerts.append(Alert(
                id=self._next_alert_id(),
                severity=AlertSeverity.WARNING if starvation_pct < 50 else AlertSeverity.CRITICAL,
                category=AlertCategory.PRODUCTION,
                title="High input starvation",
                description=(
                    f"{snapshot.starved_assembler_count}/{snapshot.assembler_count} "
                    f"assemblers ({starvation_pct:.0f}%) are input-starved. "
                    f"Production throughput significantly reduced."
                ),
                metric_value=starvation_pct,
                threshold=self._thresholds["starvation_percent"],
            ))

        if blocking_pct > self._thresholds["blocking_percent"]:
            alerts.append(Alert(
                id=self._next_alert_id(),
                severity=AlertSeverity.WARNING if blocking_pct < 50 else AlertSeverity.CRITICAL,
                category=AlertCategory.PRODUCTION,
                title="High output blocking",
                description=(
                    f"{snapshot.blocked_assembler_count}/{snapshot.assembler_count} "
                    f"assemblers ({blocking_pct:.0f}%) are output-blocked. "
                    f"Downstream consumption is insufficient."
                ),
                metric_value=blocking_pct,
                threshold=self._thresholds["blocking_percent"],
            ))

        return alerts

    def _check_production_trend(self, snapshot: FactorySnapshot) -> List[Alert]:
        """Check for production drops relative to moving average."""
        alerts: List[Alert] = []

        if len(self._history) < 3:
            return alerts

        # Calculate moving average of last N snapshots (excluding current)
        recent = list(self._history)[-6:-1]  # Last 5 before current
        if not recent:
            return alerts

        avg_production = sum(s.total_production_rate for s in recent) / len(recent)

        if avg_production > 0:
            drop_pct = (
                (avg_production - snapshot.total_production_rate) / avg_production * 100
            )
            if drop_pct > self._thresholds["production_drop_percent"]:
                alerts.append(Alert(
                    id=self._next_alert_id(),
                    severity=AlertSeverity.CRITICAL,
                    category=AlertCategory.PRODUCTION,
                    title="Production drop detected",
                    description=(
                        f"Total production dropped {drop_pct:.0f}% from moving average. "
                        f"Current: {snapshot.total_production_rate:.0f}/min, "
                        f"Average: {avg_production:.0f}/min."
                    ),
                    metric_value=drop_pct,
                    threshold=self._thresholds["production_drop_percent"],
                ))

        return alerts

    def _check_efficiency(self, snapshot: FactorySnapshot) -> List[Alert]:
        """Check for low overall efficiency."""
        alerts: List[Alert] = []

        if snapshot.assembler_count == 0:
            return alerts

        if snapshot.efficiency_percent < self._thresholds["min_efficiency_percent"]:
            alerts.append(Alert(
                id=self._next_alert_id(),
                severity=AlertSeverity.WARNING,
                category=AlertCategory.EFFICIENCY,
                title="Low factory efficiency",
                description=(
                    f"Average assembler efficiency is {snapshot.efficiency_percent:.0f}%, "
                    f"below the {self._thresholds['min_efficiency_percent']:.0f}% threshold. "
                    f"Check power supply and input logistics."
                ),
                metric_value=snapshot.efficiency_percent,
                threshold=self._thresholds["min_efficiency_percent"],
            ))

        return alerts

    def _resolve_stale_alerts(self, snapshot: FactorySnapshot) -> None:
        """Auto-resolve alerts whose conditions no longer apply."""
        for alert in self._alerts:
            if alert.resolved:
                continue

            if alert.category == AlertCategory.POWER and "deficit" in alert.title.lower():
                if snapshot.power_surplus_mw >= 0:
                    alert.resolved = True

            if alert.category == AlertCategory.EFFICIENCY:
                if snapshot.efficiency_percent >= self._thresholds["min_efficiency_percent"]:
                    alert.resolved = True

    def get_status(self) -> Dict[str, Any]:
        """Get current monitoring status.

        Returns:
            Dictionary with current status, active alerts, and history summary.
        """
        active_alerts = self.alerts
        latest = self._history[-1] if self._history else None

        result: Dict[str, Any] = {
            "monitoring_active": True,
            "snapshots_collected": len(self._history),
            "active_alerts": len(active_alerts),
            "total_alerts_fired": len(self._alerts),
            "thresholds": self._thresholds,
        }

        if latest:
            result["latest_snapshot"] = latest.to_dict()

        if active_alerts:
            result["alerts"] = [a.to_dict() for a in active_alerts[:10]]

        return result
