"""Tests for the agentic SCM layer (monitor, advisor, forecaster).

Run with: pytest tests/test_agentic.py -v
"""

import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

# Add src and tests to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from mcp_server.models.factory_state import (
    AssemblerMetrics,
    BeltMetrics,
    FactoryState,
    ItemMetrics,
    PlanetState,
    PowerMetrics,
)
from agentic.monitor import FactoryMonitor, AlertSeverity, AlertCategory
from agentic.advisor import SupplyChainAdvisor, RecommendationCategory
from agentic.forecaster import DemandForecaster


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

def make_factory_state(
    power_gen: float = 100.0,
    power_con: float = 80.0,
    assembler_count: int = 10,
    starved_count: int = 0,
    blocked_count: int = 0,
    production_items: dict = None,
) -> FactoryState:
    """Create a FactoryState for testing."""
    planet = PlanetState(
        planet_id=1,
        planet_name="Test Planet",
        power=PowerMetrics(
            generation_mw=power_gen,
            consumption_mw=power_con,
        ),
    )

    for i in range(assembler_count):
        planet.assemblers.append(AssemblerMetrics(
            assembler_id=i + 1,
            recipe_id=1,
            production_rate=60.0 if i >= starved_count else 20.0,
            theoretical_max=60.0,
            input_starved=i < starved_count,
            output_blocked=(not (i < starved_count)) and i < (starved_count + blocked_count),
        ))

    if production_items:
        for name, (prod, cons, storage) in production_items.items():
            planet.production[name] = ItemMetrics(
                item_name=name,
                production_rate=prod,
                consumption_rate=cons,
                current_storage=storage,
            )

    return FactoryState(
        timestamp=datetime.now(),
        planets={1: planet},
    )


# ---------------------------------------------------------------------------
# FactoryMonitor tests
# ---------------------------------------------------------------------------

class TestFactoryMonitor:
    """Tests for FactoryMonitor."""

    def test_init(self):
        """Monitor initializes with empty state."""
        monitor = FactoryMonitor()
        assert len(monitor.history) == 0
        assert len(monitor.alerts) == 0

    def test_take_snapshot(self):
        """Snapshot captures factory KPIs."""
        monitor = FactoryMonitor()
        state = make_factory_state()
        snapshot = monitor.take_snapshot(state)

        assert snapshot.assembler_count == 10
        assert snapshot.total_power_generation_mw == 100.0
        assert snapshot.total_power_consumption_mw == 80.0
        assert snapshot.power_surplus_mw == 20.0
        assert len(monitor.history) == 1

    def test_snapshot_history(self):
        """History tracks multiple snapshots."""
        monitor = FactoryMonitor(max_history=5)
        state = make_factory_state()

        for _ in range(7):
            monitor.take_snapshot(state)

        # Should be capped at 5
        assert len(monitor.history) == 5

    def test_power_deficit_alert(self):
        """Detects power deficit and fires alert."""
        monitor = FactoryMonitor()
        state = make_factory_state(power_gen=50.0, power_con=100.0)

        alerts = monitor.check_anomalies(state)

        # Should have at least one power alert
        power_alerts = [a for a in alerts if a.category == AlertCategory.POWER]
        assert len(power_alerts) >= 1
        assert any(a.severity == AlertSeverity.CRITICAL for a in power_alerts)

    def test_no_alert_healthy_factory(self):
        """No alerts for a healthy factory."""
        monitor = FactoryMonitor()
        state = make_factory_state(
            power_gen=200.0,
            power_con=80.0,
            assembler_count=10,
        )

        alerts = monitor.check_anomalies(state)

        # Should have no critical/warning alerts (maybe info)
        critical = [a for a in alerts if a.severity in (AlertSeverity.CRITICAL, AlertSeverity.WARNING)]
        assert len(critical) == 0

    def test_starvation_alert(self):
        """Detects high starvation rate."""
        monitor = FactoryMonitor()
        state = make_factory_state(assembler_count=10, starved_count=5)

        alerts = monitor.check_anomalies(state)

        prod_alerts = [a for a in alerts if a.category == AlertCategory.PRODUCTION]
        assert any("starvation" in a.title.lower() for a in prod_alerts)

    def test_blocking_alert(self):
        """Detects high output blocking rate."""
        monitor = FactoryMonitor()
        state = make_factory_state(assembler_count=10, blocked_count=5)

        alerts = monitor.check_anomalies(state)

        prod_alerts = [a for a in alerts if a.category == AlertCategory.PRODUCTION]
        assert any("blocking" in a.title.lower() for a in prod_alerts)

    def test_efficiency_alert(self):
        """Detects low efficiency."""
        monitor = FactoryMonitor()
        # Create factory with low-efficiency assemblers
        planet = PlanetState(
            planet_id=1,
            planet_name="Low Eff",
            power=PowerMetrics(generation_mw=200, consumption_mw=80),
        )
        for i in range(10):
            planet.assemblers.append(AssemblerMetrics(
                assembler_id=i,
                recipe_id=1,
                production_rate=20.0,  # Very low compared to theoretical
                theoretical_max=60.0,
            ))
        state = FactoryState(timestamp=datetime.now(), planets={1: planet})

        alerts = monitor.check_anomalies(state)

        eff_alerts = [a for a in alerts if a.category == AlertCategory.EFFICIENCY]
        assert len(eff_alerts) >= 1

    def test_production_drop_detection(self):
        """Detects production drop from moving average."""
        monitor = FactoryMonitor()

        # Build up history with stable production
        for _ in range(5):
            state = make_factory_state(
                production_items={"iron-ingot": (600.0, 300.0, 1000)},
            )
            monitor.check_anomalies(state)

        # Now drop production significantly
        state = make_factory_state(
            production_items={"iron-ingot": (100.0, 300.0, 1000)},
        )
        alerts = monitor.check_anomalies(state)

        prod_alerts = [a for a in alerts if "drop" in a.title.lower()]
        assert len(prod_alerts) >= 1

    def test_alert_auto_resolve(self):
        """Alerts are auto-resolved when condition clears."""
        monitor = FactoryMonitor()

        # Trigger power deficit
        state = make_factory_state(power_gen=50.0, power_con=100.0)
        monitor.check_anomalies(state)
        assert len(monitor.alerts) >= 1

        # Resolve the deficit
        state = make_factory_state(power_gen=200.0, power_con=80.0)
        monitor.check_anomalies(state)

        # Original alerts should be resolved
        resolved = [a for a in monitor.all_alerts if a.resolved]
        assert len(resolved) >= 1

    def test_get_status(self):
        """get_status returns comprehensive status."""
        monitor = FactoryMonitor()
        state = make_factory_state()
        monitor.check_anomalies(state)

        status = monitor.get_status()
        assert "monitoring_active" in status
        assert "snapshots_collected" in status
        assert "latest_snapshot" in status
        assert status["snapshots_collected"] == 1

    def test_custom_thresholds(self):
        """Custom thresholds override defaults."""
        monitor = FactoryMonitor(thresholds={"starvation_percent": 90.0})

        # 50% starvation -- below 90% threshold
        state = make_factory_state(assembler_count=10, starved_count=5)
        alerts = monitor.check_anomalies(state)

        # Should NOT trigger starvation alert with 90% threshold
        starv_alerts = [a for a in alerts if "starvation" in a.title.lower()]
        assert len(starv_alerts) == 0


# ---------------------------------------------------------------------------
# SupplyChainAdvisor tests
# ---------------------------------------------------------------------------

class TestSupplyChainAdvisor:
    """Tests for SupplyChainAdvisor."""

    def test_init(self):
        """Advisor initializes."""
        advisor = SupplyChainAdvisor()
        assert advisor is not None

    def test_power_deficit_recommendation(self):
        """Generates power recommendations for deficit."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state(power_gen=50.0, power_con=100.0)

        result = advisor.analyze(state)

        assert result["recommendation_count"] >= 1
        recs = result["recommendations"]
        power_recs = [r for r in recs if r["category"] == "power"]
        assert len(power_recs) >= 1
        assert power_recs[0]["priority"] == 1  # Highest priority

    def test_no_recommendations_healthy(self):
        """Healthy factory gets minimal recommendations."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state(
            power_gen=200.0,
            power_con=80.0,
            assembler_count=10,
        )

        result = advisor.analyze(state)
        # May have some minor recommendations but no urgent ones
        urgent = [r for r in result["recommendations"] if r["priority"] <= 2]
        assert len(urgent) == 0

    def test_bottleneck_recommendations(self):
        """Generates recommendations from bottleneck analysis results."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state()

        bottleneck_results = {
            "bottlenecks": [
                {
                    "item": "Iron Ingot",
                    "type": "input_starvation",
                    "severity": 70.0,
                    "assembler_count": 10,
                    "recipe_id": 1,
                    "planet_id": 1,
                    "upstream_items": ["Iron Ore"],
                    "downstream_impact": ["Gear"],
                },
            ],
        }

        result = advisor.analyze(state, bottleneck_results=bottleneck_results)

        prod_recs = [r for r in result["recommendations"] if r["category"] == "production"]
        assert len(prod_recs) >= 1

    def test_logistics_recommendations(self):
        """Generates belt upgrade recommendations."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state()

        logistics_results = {
            "saturated_belts": [
                {
                    "item": "iron-ingot",
                    "saturation": 98.0,
                    "max_throughput": 6.0,  # mk1 belt
                    "planet_id": 1,
                },
            ],
        }

        result = advisor.analyze(state, logistics_results=logistics_results)

        logi_recs = [r for r in result["recommendations"] if r["category"] == "logistics"]
        assert len(logi_recs) >= 1
        assert "upgrade" in logi_recs[0]["title"].lower() or "belt" in logi_recs[0]["title"].lower()

    def test_scaling_recommendations(self):
        """Generates scaling recommendations for deficit items."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state(
            production_items={
                "iron-ingot": (100.0, 300.0, 500),  # Big deficit
            },
        )

        result = advisor.analyze(state)

        scale_recs = [r for r in result["recommendations"] if "scale" in r["title"].lower()]
        assert len(scale_recs) >= 1

    def test_recommendation_sorting(self):
        """Recommendations are sorted by priority."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state(
            power_gen=50.0,
            power_con=100.0,
            assembler_count=10,
            starved_count=5,
        )

        result = advisor.analyze(state)

        recs = result["recommendations"]
        if len(recs) >= 2:
            priorities = [r["priority"] for r in recs]
            assert priorities == sorted(priorities)

    def test_summary(self):
        """Summary provides overview of recommendations."""
        advisor = SupplyChainAdvisor()
        state = make_factory_state(power_gen=50.0, power_con=100.0)

        result = advisor.analyze(state)

        assert "summary" in result
        summary = result["summary"]
        assert "total" in summary
        assert "urgent_count" in summary
        assert "by_category" in summary


# ---------------------------------------------------------------------------
# DemandForecaster tests
# ---------------------------------------------------------------------------

class TestDemandForecaster:
    """Tests for DemandForecaster."""

    def test_init(self):
        """Forecaster initializes."""
        forecaster = DemandForecaster()
        assert len(forecaster.get_tracked_items()) == 0

    def test_add_data(self):
        """Data points are tracked per item."""
        forecaster = DemandForecaster()
        forecaster.add_data("iron-ingot", 1000, 120.0)
        forecaster.add_data("iron-ingot", 1060, 125.0)

        assert "iron-ingot" in forecaster.get_tracked_items()
        assert forecaster.get_data_points("iron-ingot") == 2

    def test_add_bulk_data(self):
        """Bulk data addition works."""
        forecaster = DemandForecaster()
        data = [(1000 + i * 60, 100 + i) for i in range(10)]
        forecaster.add_bulk_data("copper-ingot", data)

        assert forecaster.get_data_points("copper-ingot") == 10

    def test_forecast_insufficient_data(self):
        """Forecast returns None with insufficient data."""
        forecaster = DemandForecaster()
        forecaster.add_data("iron-ingot", 1000, 120.0)

        result = forecaster.forecast_item("iron-ingot")
        assert result is None  # Need at least 2 data points

    def test_forecast_stable_demand(self):
        """Forecasts stable demand correctly."""
        forecaster = DemandForecaster(window_size=5)

        # Add stable data
        for i in range(10):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        # With production matching consumption, no stockout risk
        forecast = forecaster.forecast_item(
            "iron-ingot", current_storage=5000, production_rate=100.0
        )

        assert forecast is not None
        assert forecast.trend == "stable"
        assert forecast.predicted_rate == pytest.approx(100.0, abs=5.0)
        assert forecast.stockout_risk == "none"  # Net consumption <= 0

    def test_forecast_increasing_demand(self):
        """Detects increasing demand trend."""
        forecaster = DemandForecaster(window_size=5)

        # Add increasing data
        for i in range(10):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0 + i * 10)

        forecast = forecaster.forecast_item("iron-ingot")

        assert forecast is not None
        assert forecast.trend == "increasing"
        assert forecast.trend_slope > 0

    def test_forecast_decreasing_demand(self):
        """Detects decreasing demand trend."""
        forecaster = DemandForecaster(window_size=5)

        # Add decreasing data
        for i in range(10):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 200.0 - i * 10)

        forecast = forecaster.forecast_item("iron-ingot")

        assert forecast is not None
        assert forecast.trend == "decreasing"
        assert forecast.trend_slope < 0

    def test_stockout_detection(self):
        """Detects stockout risk."""
        forecaster = DemandForecaster(window_size=5)

        for i in range(5):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        forecast = forecaster.forecast_item(
            "iron-ingot",
            current_storage=200,
            production_rate=50.0,  # Producing less than consuming
        )

        assert forecast is not None
        assert forecast.stockout_risk != "none"
        assert forecast.periods_until_stockout is not None
        assert forecast.periods_until_stockout > 0

    def test_no_stockout_with_surplus(self):
        """No stockout risk when production exceeds consumption."""
        forecaster = DemandForecaster(window_size=5)

        for i in range(5):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        forecast = forecaster.forecast_item(
            "iron-ingot",
            current_storage=5000,
            production_rate=200.0,  # Producing more than consuming
        )

        assert forecast is not None
        assert forecast.stockout_risk == "none"

    def test_forecast_all(self):
        """Forecast all tracked items."""
        forecaster = DemandForecaster(window_size=3)

        for i in range(5):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)
            forecaster.add_data("copper-ingot", 1000 + i * 60, 50.0)

        result = forecaster.forecast_all(
            storage_by_item={"iron-ingot": 1000, "copper-ingot": 500},
        )

        assert result["forecast_count"] == 2
        assert "summary" in result
        assert result["summary"]["items_tracked"] == 2

    def test_max_history_cap(self):
        """Data is capped at max_history."""
        forecaster = DemandForecaster(max_history=10)

        for i in range(20):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        assert forecaster.get_data_points("iron-ingot") == 10

    def test_clear_data(self):
        """Clear data works for specific item and all."""
        forecaster = DemandForecaster()
        forecaster.add_data("iron-ingot", 1000, 100.0)
        forecaster.add_data("copper-ingot", 1000, 50.0)

        forecaster.clear("iron-ingot")
        assert "iron-ingot" not in forecaster.get_tracked_items()
        assert "copper-ingot" in forecaster.get_tracked_items()

        forecaster.clear()
        assert len(forecaster.get_tracked_items()) == 0

    def test_to_dict_serialization(self):
        """Forecast serializes to dict correctly."""
        forecaster = DemandForecaster(window_size=3)

        for i in range(5):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        forecast = forecaster.forecast_item("iron-ingot", current_storage=1000)
        assert forecast is not None

        d = forecast.to_dict()
        assert "item_name" in d
        assert "predicted_rate" in d
        assert "trend" in d
        assert "stockout_risk" in d
        assert "confidence" in d

    def test_critical_stockout(self):
        """Critical stockout when storage is zero and consumption positive."""
        forecaster = DemandForecaster(window_size=3)

        for i in range(5):
            forecaster.add_data("iron-ingot", 1000 + i * 60, 100.0)

        forecast = forecaster.forecast_item(
            "iron-ingot",
            current_storage=0,
            production_rate=50.0,  # Producing less than consuming
        )

        assert forecast is not None
        assert forecast.stockout_risk == "critical"
