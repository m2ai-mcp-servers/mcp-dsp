"""
Tests using the mock save file fixture.

Exercises the full save-file-to-analysis pipeline with realistic
data structures (dataclass-based, not MagicMock).

Run with: pytest tests/test_mock_save_pipeline.py -v
"""

import asyncio
import sys
from pathlib import Path

import pytest

# Add src and tests to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from fixtures.mock_save import create_mock_game_save, MockGameSave
from mcp_server.models.factory_state import FactoryState
from mcp_server.tools.bottleneck_analyzer import BottleneckAnalyzer
from mcp_server.tools.power_analyzer import PowerAnalyzer
from mcp_server.tools.logistics_analyzer import LogisticsAnalyzer


class TestMockSaveBasic:
    """Basic mock save creation and parsing."""

    def test_create_default_save(self):
        """Default mock save creates valid structure."""
        save = create_mock_game_save()
        assert save.gameData is not None
        assert len(save.gameData.factories) == 1
        assert save.majorGameVersion == 0
        assert save.minorGameVersion == 10

    def test_create_multi_planet_save(self):
        """Multi-planet save creates correct factory count."""
        save = create_mock_game_save(planets=3)
        assert len(save.gameData.factories) == 3
        planet_ids = [f.planetId for f in save.gameData.factories]
        assert planet_ids == [1, 2, 3]

    def test_parse_mock_save(self):
        """FactoryState.from_save_data parses mock save correctly."""
        save = create_mock_game_save(assemblers_per_planet=10)
        state = FactoryState.from_save_data(save)

        assert len(state.planets) == 1
        planet = state.planets[1]
        assert len(planet.assemblers) == 10

    def test_power_extraction(self):
        """Power metrics are extracted from mock save."""
        save = create_mock_game_save(power_gen_mw=120.0, power_con_mw=80.0)
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        assert planet.power is not None
        assert planet.power.generation_mw == pytest.approx(120.0, rel=0.02)
        assert planet.power.consumption_mw == pytest.approx(80.0, rel=0.02)
        assert planet.power.surplus_mw > 0

    def test_accumulator_charge(self):
        """Accumulator charge is extracted correctly."""
        save = create_mock_game_save(accumulator_charge_pct=75.0)
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        assert planet.power is not None
        assert planet.power.accumulator_charge_percent == pytest.approx(75.0, rel=0.01)


class TestMockSaveProductionRates:
    """Verify production rate calculation from mock save data."""

    def test_production_rates_nonzero(self):
        """Assemblers have calculated production rates (Gap 2 fix)."""
        save = create_mock_game_save(assemblers_per_planet=5)
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        for asm in planet.assemblers:
            assert asm.theoretical_max > 0, f"recipe {asm.recipe_id} should have theoretical rate"
            assert asm.production_rate > 0, f"recipe {asm.recipe_id} should have production rate"

    def test_speed_override_affects_rate(self):
        """Custom speed reduces production rate proportionally."""
        save_full = create_mock_game_save(assemblers_per_planet=1, speed_override=10000)
        save_half = create_mock_game_save(assemblers_per_planet=1, speed_override=5000)

        state_full = FactoryState.from_save_data(save_full)
        state_half = FactoryState.from_save_data(save_half)

        rate_full = state_full.planets[1].assemblers[0].production_rate
        rate_half = state_half.planets[1].assemblers[0].production_rate

        assert rate_half == pytest.approx(rate_full * 0.5, rel=0.01)

    def test_starvation_detection(self):
        """Input starvation is detected from served/needs arrays."""
        save = create_mock_game_save(
            assemblers_per_planet=10,
            starved_ratio=0.5,
        )
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        starved = [a for a in planet.assemblers if a.input_starved]
        assert len(starved) == 5

    def test_output_blocking_detection(self):
        """Output blocking is detected from produced/max arrays."""
        save = create_mock_game_save(
            assemblers_per_planet=10,
            blocked_ratio=0.3,
        )
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        blocked = [a for a in planet.assemblers if a.output_blocked]
        assert len(blocked) == 3


class TestMockSaveStatistics:
    """Test production statistics merging (Gap 3 fix)."""

    def test_statistics_merged(self):
        """Production statistics populate planet.production dict."""
        save = create_mock_game_save(
            assemblers_per_planet=5,
            include_statistics=True,
        )
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        assert len(planet.production) > 0

    def test_statistics_rates(self):
        """Production rates from statistics are calculated correctly."""
        save = create_mock_game_save(
            assemblers_per_planet=5,
            include_statistics=True,
        )
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        for item_name, metrics in planet.production.items():
            assert metrics.production_rate >= 0
            assert metrics.consumption_rate >= 0

    def test_no_statistics(self):
        """Without statistics, production dict is empty."""
        save = create_mock_game_save(
            assemblers_per_planet=5,
            include_statistics=False,
        )
        state = FactoryState.from_save_data(save)
        planet = state.planets[1]

        assert len(planet.production) == 0


class TestMockSaveAnalyzerPipeline:
    """Full pipeline: mock save -> FactoryState -> Analyzers."""

    @pytest.mark.asyncio
    async def test_bottleneck_analysis_from_save(self):
        """Bottleneck analyzer processes mock save data."""
        save = create_mock_game_save(
            assemblers_per_planet=20,
            starved_ratio=0.4,
        )
        state = FactoryState.from_save_data(save)

        analyzer = BottleneckAnalyzer()
        result = await analyzer.analyze(state)

        assert result["planets_analyzed"] == 1
        assert result["total_assemblers"] == 20
        # Should detect starvation bottlenecks
        assert result["bottlenecks_found"] >= 1

    @pytest.mark.asyncio
    async def test_power_analysis_from_save(self):
        """Power analyzer processes mock save data."""
        save = create_mock_game_save(
            power_gen_mw=50.0,
            power_con_mw=100.0,
        )
        state = FactoryState.from_save_data(save)

        analyzer = PowerAnalyzer()
        result = await analyzer.analyze(state)

        assert result["summary"]["net_surplus_mw"] < 0
        assert result["summary"]["planets_with_deficit"] == 1

    @pytest.mark.asyncio
    async def test_logistics_analysis_from_save(self):
        """Logistics analyzer processes mock save data (no belts in save)."""
        save = create_mock_game_save(assemblers_per_planet=10)
        state = FactoryState.from_save_data(save)

        analyzer = LogisticsAnalyzer()
        result = await analyzer.analyze(state)

        # Save files don't have belt data, but throughput analysis works from assemblers
        assert "summary" in result
        assert result["summary"]["saturated_count"] == 0

    @pytest.mark.asyncio
    async def test_multi_planet_analysis(self):
        """Multi-planet save produces multi-planet analysis."""
        save = create_mock_game_save(
            planets=3,
            assemblers_per_planet=10,
            power_gen_mw=100.0,
            power_con_mw=80.0,
        )
        state = FactoryState.from_save_data(save)

        analyzer = BottleneckAnalyzer()
        result = await analyzer.analyze(state)
        assert result["planets_analyzed"] == 3

        power = PowerAnalyzer()
        power_result = await power.analyze(state)
        assert len(power_result["planets"]) == 3
