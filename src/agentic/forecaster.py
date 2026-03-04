"""Demand forecasting using simple moving average and trend detection.

Takes historical consumption data (time series), predicts demand
for next N periods, and flags items approaching stockout.
No ML dependencies -- pure statistics module.
"""

import logging
import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class ConsumptionDataPoint:
    """A single data point in a consumption time series."""
    timestamp: float  # Unix timestamp
    rate: float       # items/min at this point


@dataclass
class ItemForecast:
    """Demand forecast for a single item."""
    item_name: str
    current_rate: float        # Current consumption rate (items/min)
    predicted_rate: float      # Predicted rate for next period
    trend: str                 # "increasing", "decreasing", "stable"
    trend_slope: float         # Rate of change per period
    confidence: float          # 0-1 confidence in prediction
    current_storage: int       # Current inventory count
    periods_until_stockout: Optional[float]  # None if not at risk
    stockout_risk: str         # "none", "low", "medium", "high", "critical"
    moving_average: float      # SMA value
    data_points: int           # Number of data points used

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "item_name": self.item_name,
            "current_rate": round(self.current_rate, 2),
            "predicted_rate": round(self.predicted_rate, 2),
            "trend": self.trend,
            "trend_slope": round(self.trend_slope, 4),
            "confidence": round(self.confidence, 2),
            "current_storage": self.current_storage,
            "periods_until_stockout": (
                round(self.periods_until_stockout, 1)
                if self.periods_until_stockout is not None
                else None
            ),
            "stockout_risk": self.stockout_risk,
            "moving_average": round(self.moving_average, 2),
            "data_points": self.data_points,
        }


class DemandForecaster:
    """Forecasts demand using simple moving average and trend detection.

    Approach:
    - Simple Moving Average (SMA) over configurable window
    - Linear trend detection via least-squares slope
    - Stockout prediction based on net consumption rate and inventory
    - No external dependencies (pure Python math/statistics)

    Usage:
        forecaster = DemandForecaster(window_size=5)
        forecaster.add_data("iron-ingot", timestamp=1000, rate=120.0)
        forecaster.add_data("iron-ingot", timestamp=1060, rate=125.0)
        ...
        forecast = forecaster.forecast_item("iron-ingot", current_storage=5000)
    """

    def __init__(
        self,
        window_size: int = 5,
        max_history: int = 100,
    ) -> None:
        """Initialize the demand forecaster.

        Args:
            window_size: Number of periods for moving average.
            max_history: Maximum data points to keep per item.
        """
        self._window_size = window_size
        self._max_history = max_history
        self._data: Dict[str, List[ConsumptionDataPoint]] = {}

    def add_data(
        self,
        item_name: str,
        timestamp: float,
        rate: float,
    ) -> None:
        """Add a consumption data point for an item.

        Args:
            item_name: Item identifier.
            timestamp: Unix timestamp of the observation.
            rate: Consumption rate (items/min) at this time.
        """
        if item_name not in self._data:
            self._data[item_name] = []

        self._data[item_name].append(ConsumptionDataPoint(
            timestamp=timestamp,
            rate=rate,
        ))

        # Trim to max history
        if len(self._data[item_name]) > self._max_history:
            self._data[item_name] = self._data[item_name][-self._max_history:]

    def add_bulk_data(
        self,
        item_name: str,
        data_points: List[Tuple[float, float]],
    ) -> None:
        """Add multiple data points at once.

        Args:
            item_name: Item identifier.
            data_points: List of (timestamp, rate) tuples.
        """
        for ts, rate in data_points:
            self.add_data(item_name, ts, rate)

    def forecast_item(
        self,
        item_name: str,
        current_storage: int = 0,
        production_rate: float = 0.0,
        periods_ahead: int = 1,
    ) -> Optional[ItemForecast]:
        """Forecast demand for a specific item.

        Args:
            item_name: Item to forecast.
            current_storage: Current inventory count.
            production_rate: Current production rate (items/min).
            periods_ahead: Number of periods to forecast ahead.

        Returns:
            ItemForecast or None if insufficient data.
        """
        data = self._data.get(item_name)
        if not data or len(data) < 2:
            return None

        rates = [dp.rate for dp in data]

        # Calculate simple moving average
        window = min(self._window_size, len(rates))
        sma = statistics.mean(rates[-window:])

        # Calculate trend via linear regression slope
        slope, confidence = self._calculate_trend(rates)

        # Determine trend direction
        if abs(slope) < sma * 0.02:  # <2% change = stable
            trend = "stable"
        elif slope > 0:
            trend = "increasing"
        else:
            trend = "decreasing"

        # Predict future rate
        predicted_rate = sma + slope * periods_ahead

        # Ensure predicted rate doesn't go negative
        predicted_rate = max(0, predicted_rate)

        # Calculate stockout risk
        net_consumption = predicted_rate - production_rate
        periods_until_stockout = None
        stockout_risk = "none"

        if net_consumption > 0 and current_storage > 0:
            # Convert rate to items/period (assuming 1 period = 1 minute)
            periods_until_stockout = current_storage / net_consumption

            if periods_until_stockout < 5:
                stockout_risk = "critical"
            elif periods_until_stockout < 15:
                stockout_risk = "high"
            elif periods_until_stockout < 60:
                stockout_risk = "medium"
            elif periods_until_stockout < 300:
                stockout_risk = "low"
        elif net_consumption <= 0:
            stockout_risk = "none"
        elif current_storage == 0:
            stockout_risk = "critical" if net_consumption > 0 else "none"

        return ItemForecast(
            item_name=item_name,
            current_rate=rates[-1],
            predicted_rate=predicted_rate,
            trend=trend,
            trend_slope=slope,
            confidence=confidence,
            current_storage=current_storage,
            periods_until_stockout=periods_until_stockout,
            stockout_risk=stockout_risk,
            moving_average=sma,
            data_points=len(data),
        )

    def forecast_all(
        self,
        storage_by_item: Optional[Dict[str, int]] = None,
        production_by_item: Optional[Dict[str, float]] = None,
        periods_ahead: int = 1,
    ) -> Dict[str, Any]:
        """Forecast demand for all tracked items.

        Args:
            storage_by_item: Current storage per item.
            production_by_item: Current production rate per item.
            periods_ahead: Number of periods to forecast ahead.

        Returns:
            Dictionary with forecasts for all items.
        """
        storage = storage_by_item or {}
        production = production_by_item or {}

        forecasts: List[ItemForecast] = []
        stockout_warnings: List[Dict[str, Any]] = []

        for item_name in self._data:
            forecast = self.forecast_item(
                item_name=item_name,
                current_storage=storage.get(item_name, 0),
                production_rate=production.get(item_name, 0.0),
                periods_ahead=periods_ahead,
            )

            if forecast:
                forecasts.append(forecast)

                if forecast.stockout_risk in ("high", "critical"):
                    stockout_warnings.append({
                        "item": item_name,
                        "risk": forecast.stockout_risk,
                        "periods_until_stockout": forecast.periods_until_stockout,
                        "current_storage": forecast.current_storage,
                        "consumption_rate": forecast.current_rate,
                    })

        # Sort forecasts by stockout risk (critical first)
        risk_order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "none": 4}
        forecasts.sort(key=lambda f: risk_order.get(f.stockout_risk, 5))

        return {
            "forecast_count": len(forecasts),
            "periods_ahead": periods_ahead,
            "stockout_warnings": stockout_warnings,
            "forecasts": [f.to_dict() for f in forecasts],
            "summary": {
                "items_tracked": len(self._data),
                "items_with_data": len(forecasts),
                "increasing_demand": sum(1 for f in forecasts if f.trend == "increasing"),
                "decreasing_demand": sum(1 for f in forecasts if f.trend == "decreasing"),
                "stable_demand": sum(1 for f in forecasts if f.trend == "stable"),
                "stockout_risk_items": len(stockout_warnings),
            },
        }

    def _calculate_trend(self, rates: List[float]) -> Tuple[float, float]:
        """Calculate linear trend slope and confidence.

        Uses least-squares linear regression on the last N data points.

        Args:
            rates: Historical rates.

        Returns:
            Tuple of (slope, r_squared confidence).
        """
        n = min(len(rates), self._window_size * 2)
        if n < 2:
            return 0.0, 0.0

        recent = rates[-n:]
        x = list(range(n))
        y = recent

        # Least squares: y = mx + b
        x_mean = statistics.mean(x)
        y_mean = statistics.mean(y)

        numerator = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, y))
        denominator = sum((xi - x_mean) ** 2 for xi in x)

        if denominator == 0:
            return 0.0, 0.0

        slope = numerator / denominator

        # R-squared for confidence
        y_pred = [slope * xi + (y_mean - slope * x_mean) for xi in x]
        ss_res = sum((yi - yp) ** 2 for yi, yp in zip(y, y_pred))
        ss_tot = sum((yi - y_mean) ** 2 for yi in y)

        r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
        r_squared = max(0.0, min(1.0, r_squared))  # Clamp to [0, 1]

        return slope, r_squared

    def get_tracked_items(self) -> List[str]:
        """Get list of items being tracked."""
        return list(self._data.keys())

    def get_data_points(self, item_name: str) -> int:
        """Get number of data points for an item."""
        return len(self._data.get(item_name, []))

    def clear(self, item_name: Optional[str] = None) -> None:
        """Clear data for a specific item or all items."""
        if item_name:
            self._data.pop(item_name, None)
        else:
            self._data.clear()
