"""
Integration test harness for mcp-dsp-game.

Tests the full pipeline WITHOUT a live game or real save files:
1. Mock WebSocket server simulating the BepInEx C# plugin
2. Realistic MetricsSnapshot JSON matching the exact C# schema
3. End-to-end: WebSocket -> RealTimeStream -> Router -> Analyzers -> MCP tools
4. Mock save data path through FactoryState.from_save_data()

Run with: pytest tests/test_integration_harness.py -v
"""

import asyncio
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import websockets
from websockets import serve

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from mcp_server.models.factory_state import (
    AssemblerMetrics,
    BeltMetrics,
    FactoryState,
    ItemMetrics,
    PlanetState,
    PowerMetrics,
)
from mcp_server.data_sources.realtime_stream import RealTimeStream
from mcp_server.data_sources.router import DataSourceRouter, DataSourceMode
from mcp_server.tools.bottleneck_analyzer import BottleneckAnalyzer
from mcp_server.tools.power_analyzer import PowerAnalyzer
from mcp_server.tools.logistics_analyzer import LogisticsAnalyzer

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fixtures: Realistic game data matching C# MetricsSnapshot schema
# ---------------------------------------------------------------------------

def make_metrics_snapshot(
    planet_count: int = 1,
    assemblers_per_planet: int = 20,
    belts_per_planet: int = 10,
    starved_ratio: float = 0.0,
    blocked_ratio: float = 0.0,
    power_deficit: bool = False,
    saturated_belts: int = 0,
) -> Dict[str, Any]:
    """
    Generate a realistic MetricsSnapshot matching the C# BepInEx plugin schema.

    This is the exact JSON structure produced by:
        JsonConvert.SerializeObject(metricsSnapshot, Formatting.None)
    from DysonMCP.MetricsSnapshot in MetricsSnapshot.cs
    """
    snapshot: Dict[str, Any] = {
        "timestamp": time.time(),
        "gameTick": 216000,  # 1 hour of game time at 60 ticks/sec
        "planets": {},
    }

    # DSP recipe IDs (subset matching recipes.json)
    recipes = [
        {"id": 1, "name": "Iron Ingot", "protoId": 1101},
        {"id": 2, "name": "Copper Ingot", "protoId": 1104},
        {"id": 5, "name": "Magnetic Coil", "protoId": 1202},
        {"id": 6, "name": "Circuit Board", "protoId": 1301},
        {"id": 23, "name": "Electromagnetic Matrix", "protoId": 6001},
    ]

    for planet_idx in range(planet_count):
        planet_id = planet_idx + 1
        planet_name = f"Planet {planet_id}" if planet_idx > 0 else "Starter Planet"

        # Power metrics matching C# PowerMetrics class
        gen_per_tick = 1_666_667 if not power_deficit else 500_000  # ~100MW or ~30MW
        con_per_tick = 1_333_333  # ~80MW
        acc_current = 50_000_000
        acc_max = 100_000_000

        power = {
            "generationEnergyPerTick": gen_per_tick,
            "consumptionEnergyPerTick": con_per_tick,
            "surplusEnergyPerTick": gen_per_tick - con_per_tick,
            "generationMW": gen_per_tick * 60.0 / 1_000_000,
            "consumptionMW": con_per_tick * 60.0 / 1_000_000,
            "surplusMW": (gen_per_tick - con_per_tick) * 60.0 / 1_000_000,
            "accumulatorCurrentEnergy": acc_current,
            "accumulatorMaxEnergy": acc_max,
            "accumulatorPercent": acc_current / acc_max * 100,
            "generatorCount": 8,
            "consumerCount": assemblers_per_planet + 5,
            "accumulatorCount": 4,
        }

        # Production metrics matching C# ProductionMetric class
        production: List[Dict[str, Any]] = []
        for i in range(assemblers_per_planet):
            recipe = recipes[i % len(recipes)]
            is_starved = i < int(assemblers_per_planet * starved_ratio)
            is_blocked = (not is_starved) and i < int(assemblers_per_planet * (starved_ratio + blocked_ratio))

            production.append({
                "assemblerId": 1000 + i,
                "recipeId": recipe["id"],
                "protoId": recipe["protoId"],
                "itemsProduced": 120 if not is_starved else 40,
                "productionRate": 60.0 if not is_starved else 20.0,
                "inputStarved": is_starved,
                "outputBlocked": is_blocked,
                "powerLevel": 1.0 if not power_deficit else 0.6,
            })

        # Belt metrics matching C# BeltMetric class
        belts: List[Dict[str, Any]] = []
        for i in range(belts_per_planet):
            recipe = recipes[i % len(recipes)]
            max_tp = [6.0, 12.0, 30.0][i % 3]  # Cycle through belt tiers
            is_saturated = i < saturated_belts

            belts.append({
                "beltId": 2000 + i,
                "itemType": recipe["protoId"],
                "throughput": max_tp * 0.98 if is_saturated else max_tp * 0.5,
                "maxThroughput": max_tp,
                "saturationPercent": 98.0 if is_saturated else 50.0,
                "itemCount": 30 if is_saturated else 15,
                "bufferLength": 100,
            })

        snapshot["planets"][str(planet_id)] = {
            "planetId": planet_id,
            "planetName": planet_name,
            "power": power,
            "production": production,
            "belts": belts,
        }

    return snapshot


# ---------------------------------------------------------------------------
# Mock WebSocket server (simulates BepInEx plugin)
# ---------------------------------------------------------------------------

class MockGameServer:
    """
    Simulates the BepInEx WebSocket server running inside DSP.

    Sends MetricsSnapshot JSON at 1Hz, matching the real C# plugin behavior.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.host = host
        self.port = port  # 0 = auto-assign
        self._server = None
        self._clients: List[Any] = []
        self._snapshot_fn = make_metrics_snapshot
        self._running = False
        self._broadcast_task: Optional[asyncio.Task] = None

    async def start(self) -> int:
        """Start server and return assigned port."""
        self._server = await serve(
            self._handler,
            self.host,
            0,  # auto-assign port
        )
        # Get the actual port
        for sock in self._server.sockets:
            addr = sock.getsockname()
            self.port = addr[1]
            break
        self._running = True
        self._broadcast_task = asyncio.create_task(self._broadcast_loop())
        return self.port

    async def _handler(self, websocket):
        """Handle incoming WebSocket connections."""
        self._clients.append(websocket)
        try:
            async for message in websocket:
                # Plugin doesn't expect incoming messages, but handle gracefully
                pass
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._clients.remove(websocket)

    async def _broadcast_loop(self):
        """Send metrics at ~1Hz like the real plugin."""
        while self._running:
            snapshot = self._snapshot_fn()
            snapshot["timestamp"] = time.time()  # Fresh timestamp each tick
            message = json.dumps(snapshot)
            for client in list(self._clients):
                try:
                    await client.send(message)
                except Exception:
                    pass
            await asyncio.sleep(0.1)  # 10Hz for faster tests

    def set_snapshot_factory(self, fn):
        """Set custom snapshot generator for specific test scenarios."""
        self._snapshot_fn = fn

    async def stop(self):
        """Stop the mock server."""
        self._running = False
        if self._broadcast_task:
            self._broadcast_task.cancel()
            try:
                await self._broadcast_task
            except asyncio.CancelledError:
                pass
        if self._server:
            self._server.close()
            await self._server.wait_closed()


# ---------------------------------------------------------------------------
# Tests: JSON Schema Validation
# ---------------------------------------------------------------------------

class TestCSharpSchemaCompat:
    """Verify Python parser handles the exact JSON the C# plugin produces."""

    def test_parse_full_snapshot(self):
        """from_realtime_data parses a complete C# MetricsSnapshot."""
        snapshot = make_metrics_snapshot(
            planet_count=2,
            assemblers_per_planet=10,
            belts_per_planet=5,
        )
        state = FactoryState.from_realtime_data(snapshot)

        assert len(state.planets) == 2
        assert 1 in state.planets
        assert 2 in state.planets

    def test_parse_power_from_mw_fields(self):
        """Parser uses generationMW/consumptionMW from C# computed properties."""
        snapshot = make_metrics_snapshot()
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        assert planet.power is not None
        # C# computes: gen_per_tick * 60 / 1_000_000
        expected_gen = 1_666_667 * 60.0 / 1_000_000
        assert abs(planet.power.generation_mw - expected_gen) < 0.1

    def test_parse_accumulator_percent(self):
        """Parser reads accumulatorPercent from C# computed property."""
        snapshot = make_metrics_snapshot()
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        assert planet.power is not None
        assert planet.power.accumulator_charge_percent == 50.0

    def test_parse_production_metrics(self):
        """Parser reads assembler-level production data from C# ProductionMetric."""
        snapshot = make_metrics_snapshot(assemblers_per_planet=5)
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        # 5 assemblers should produce assembler metrics
        assert len(planet.assemblers) == 5
        # Production should be aggregated by recipe
        assert len(planet.production) > 0

    def test_parse_starved_assemblers(self):
        """Parser reads inputStarved flag from C# ProductionMetric."""
        snapshot = make_metrics_snapshot(
            assemblers_per_planet=10,
            starved_ratio=0.5,
        )
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        starved = [a for a in planet.assemblers if a.input_starved]
        assert len(starved) == 5

    def test_parse_blocked_assemblers(self):
        """Parser reads outputBlocked flag from C# ProductionMetric."""
        snapshot = make_metrics_snapshot(
            assemblers_per_planet=10,
            blocked_ratio=0.3,
        )
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        blocked = [a for a in planet.assemblers if a.output_blocked]
        assert len(blocked) == 3

    def test_parse_belt_metrics(self):
        """Parser reads belt data from C# BeltMetric."""
        snapshot = make_metrics_snapshot(belts_per_planet=6)
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        assert len(planet.belts) == 6
        # Check belt IDs preserved
        belt_ids = {b.belt_id for b in planet.belts}
        assert 2000 in belt_ids

    def test_parse_empty_planet(self):
        """Parser handles planet with no assemblers or belts."""
        snapshot = {
            "timestamp": time.time(),
            "gameTick": 100,
            "planets": {
                "1": {
                    "planetId": 1,
                    "planetName": "Empty",
                    "power": {
                        "generationMW": 0,
                        "consumptionMW": 0,
                        "accumulatorPercent": 0,
                    },
                    "production": [],
                    "belts": [],
                }
            },
        }
        state = FactoryState.from_realtime_data(snapshot)
        assert len(state.planets) == 1
        planet = state.planets[1]
        assert len(planet.assemblers) == 0
        assert len(planet.belts) == 0

    def test_missing_consumption_rate_field(self):
        """
        GAP: C# ProductionMetric has NO consumptionRate field.

        The Python parser falls back to 0 for consumptionRate when parsing
        real-time data. This means consumption tracking is ONLY available
        from save files, not real-time.
        """
        snapshot = make_metrics_snapshot(assemblers_per_planet=1)
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]

        # All items should have consumption_rate = 0 from real-time data
        for item_name, metrics in planet.production.items():
            assert metrics.consumption_rate == 0.0, (
                f"Expected consumption_rate=0 from real-time data for {item_name}, "
                f"got {metrics.consumption_rate}. C# plugin does not send consumptionRate."
            )


# ---------------------------------------------------------------------------
# Tests: Mock WebSocket Integration
# ---------------------------------------------------------------------------

class TestWebSocketIntegration:
    """Test RealTimeStream against mock WebSocket server."""

    @pytest.fixture
    async def mock_server(self):
        """Start mock game server, yield (server, port), then stop."""
        server = MockGameServer()
        port = await server.start()
        yield server, port
        await server.stop()

    @pytest.mark.asyncio
    async def test_connect_to_mock_server(self, mock_server):
        """RealTimeStream can connect to mock game server."""
        server, port = mock_server
        stream = RealTimeStream(host="127.0.0.1", port=port)

        connected = await stream.connect()
        assert connected is True
        assert stream.is_connected() or stream._connected  # May not have data yet

        await stream.close()

    @pytest.mark.asyncio
    async def test_receive_state_from_mock(self, mock_server):
        """RealTimeStream receives and parses FactoryState from mock."""
        server, port = mock_server
        stream = RealTimeStream(host="127.0.0.1", port=port)

        await stream.connect()
        # Wait for at least one message
        await asyncio.sleep(0.3)

        state = stream.latest_state
        assert state is not None
        assert len(state.planets) >= 1

        await stream.close()

    @pytest.mark.asyncio
    async def test_get_current_state(self, mock_server):
        """get_current_state() returns valid FactoryState."""
        server, port = mock_server
        stream = RealTimeStream(host="127.0.0.1", port=port)

        state = await stream.get_current_state(timeout=3.0)
        assert isinstance(state, FactoryState)
        assert len(state.planets) >= 1

        await stream.close()

    @pytest.mark.asyncio
    async def test_latency_tracking(self, mock_server):
        """RealTimeStream tracks latency from game timestamps."""
        server, port = mock_server
        stream = RealTimeStream(host="127.0.0.1", port=port)

        await stream.connect()
        await asyncio.sleep(0.3)

        # Latency should be very low since mock runs on localhost
        assert stream.latency_ms < 1000  # < 1 second

        await stream.close()

    @pytest.mark.asyncio
    async def test_connection_refused_handling(self):
        """RealTimeStream handles connection refused gracefully."""
        stream = RealTimeStream(host="127.0.0.1", port=59999)  # Nothing listening
        connected = await stream.connect()
        assert connected is False
        assert not stream.is_connected()

    @pytest.mark.asyncio
    async def test_custom_snapshot_factory(self, mock_server):
        """Mock server accepts custom snapshot generators for test scenarios."""
        server, port = mock_server

        # Switch to a deficit scenario
        server.set_snapshot_factory(
            lambda: make_metrics_snapshot(power_deficit=True)
        )

        stream = RealTimeStream(host="127.0.0.1", port=port)
        state = await stream.get_current_state(timeout=3.0)

        planet = state.planets[1]
        assert planet.power is not None
        # With deficit: gen ~30MW, consumption ~80MW
        assert planet.power.surplus_mw < 0

        await stream.close()


# ---------------------------------------------------------------------------
# Tests: Router Integration
# ---------------------------------------------------------------------------

class TestRouterIntegration:
    """Test DataSourceRouter fallback behavior."""

    @pytest.fixture
    async def mock_server(self):
        server = MockGameServer()
        port = await server.start()
        yield server, port
        await server.stop()

    @pytest.mark.asyncio
    async def test_router_realtime_mode(self, mock_server):
        """Router uses real-time when game is connected."""
        server, port = mock_server
        router = DataSourceRouter(
            realtime_host="127.0.0.1",
            realtime_port=port,
        )

        connected = await router.connect_realtime()
        assert connected is True

        # Wait for data
        await asyncio.sleep(0.3)

        assert router.current_mode == DataSourceMode.REALTIME

        await router.close()

    @pytest.mark.asyncio
    async def test_router_disconnected_no_save(self):
        """Router reports disconnected when nothing available."""
        router = DataSourceRouter(
            realtime_host="127.0.0.1",
            realtime_port=59998,  # Nothing listening
        )
        # Save dir also won't exist
        router.save_parser.save_dir = None

        assert router.current_mode == DataSourceMode.DISCONNECTED

        status = router.get_status()
        assert status["current_mode"] == "disconnected"
        assert status["realtime"]["available"] is False
        assert status["save_file"]["available"] is False

    @pytest.mark.asyncio
    async def test_router_fallback_to_save(self):
        """Router falls back to save file when real-time unavailable."""
        router = DataSourceRouter(
            realtime_host="127.0.0.1",
            realtime_port=59997,  # Nothing listening
        )

        # Mock the save parser to return a state
        mock_state = FactoryState(
            timestamp=datetime.now(),
            planets={
                1: PlanetState(
                    planet_id=1,
                    planet_name="Save Planet",
                    power=PowerMetrics(generation_mw=50, consumption_mw=30),
                )
            },
        )
        router.save_parser.get_latest_state = AsyncMock(return_value=mock_state)
        router.save_parser.save_dir = Path("/fake/save/dir")

        state = await router.get_factory_state()
        assert len(state.planets) == 1
        assert state.planets[1].planet_name == "Save Planet"

    @pytest.mark.asyncio
    async def test_router_status_report(self, mock_server):
        """Router provides comprehensive status."""
        server, port = mock_server
        router = DataSourceRouter(
            realtime_host="127.0.0.1",
            realtime_port=port,
        )

        await router.connect_realtime()
        await asyncio.sleep(0.3)

        status = router.get_status()
        assert "current_mode" in status
        assert "realtime" in status
        assert "save_file" in status
        assert status["realtime"]["connected"] is True

        await router.close()


# ---------------------------------------------------------------------------
# Tests: Full Pipeline (Mock WebSocket -> Analyzers)
# ---------------------------------------------------------------------------

class TestFullPipeline:
    """End-to-end: mock game -> WebSocket -> parser -> analyzers."""

    @pytest.fixture
    async def mock_server(self):
        server = MockGameServer()
        port = await server.start()
        yield server, port
        await server.stop()

    @pytest.mark.asyncio
    async def test_bottleneck_analysis_from_websocket(self, mock_server):
        """Full pipeline: mock game -> bottleneck analysis."""
        server, port = mock_server
        server.set_snapshot_factory(
            lambda: make_metrics_snapshot(
                assemblers_per_planet=20,
                starved_ratio=0.4,
            )
        )

        stream = RealTimeStream(host="127.0.0.1", port=port)
        state = await stream.get_current_state(timeout=3.0)
        await stream.close()

        analyzer = BottleneckAnalyzer()
        result = await analyzer.analyze(state)

        assert result["planets_analyzed"] == 1
        assert result["total_assemblers"] == 20
        # Should detect starvation bottlenecks
        assert result["bottlenecks_found"] >= 1 or result["inefficient_assemblers"] > 0

    @pytest.mark.asyncio
    async def test_power_analysis_from_websocket(self, mock_server):
        """Full pipeline: mock game -> power analysis."""
        server, port = mock_server
        server.set_snapshot_factory(
            lambda: make_metrics_snapshot(power_deficit=True)
        )

        stream = RealTimeStream(host="127.0.0.1", port=port)
        state = await stream.get_current_state(timeout=3.0)
        await stream.close()

        analyzer = PowerAnalyzer()
        result = await analyzer.analyze(state)

        assert result["summary"]["net_surplus_mw"] < 0
        assert result["summary"]["planets_with_deficit"] == 1
        assert len(result["planets"]) == 1
        assert result["planets"][0]["status"] == "deficit"

    @pytest.mark.asyncio
    async def test_logistics_analysis_from_websocket(self, mock_server):
        """Full pipeline: mock game -> logistics analysis."""
        server, port = mock_server
        server.set_snapshot_factory(
            lambda: make_metrics_snapshot(
                belts_per_planet=10,
                saturated_belts=4,
            )
        )

        stream = RealTimeStream(host="127.0.0.1", port=port)
        state = await stream.get_current_state(timeout=3.0)
        await stream.close()

        analyzer = LogisticsAnalyzer()
        result = await analyzer.analyze(state, saturation_threshold=95.0)

        assert result["summary"]["saturated_count"] >= 1

    @pytest.mark.asyncio
    async def test_multi_planet_analysis(self, mock_server):
        """Full pipeline with multiple planets."""
        server, port = mock_server
        server.set_snapshot_factory(
            lambda: make_metrics_snapshot(
                planet_count=3,
                assemblers_per_planet=10,
            )
        )

        stream = RealTimeStream(host="127.0.0.1", port=port)
        state = await stream.get_current_state(timeout=3.0)
        await stream.close()

        assert len(state.planets) == 3

        analyzer = BottleneckAnalyzer()
        result = await analyzer.analyze(state)
        assert result["planets_analyzed"] == 3


# ---------------------------------------------------------------------------
# Tests: Mock Save Data Pipeline
# ---------------------------------------------------------------------------

class TestSaveDataPipeline:
    """Test the save file analysis path with mock GameSave objects."""

    def _make_mock_game_save(
        self,
        planet_count: int = 1,
        assemblers_per_planet: int = 10,
        power_gen_per_tick: int = 1_000_000,
        power_con_per_tick: int = 500_000,
    ) -> MagicMock:
        """Create a mock GameSave matching qhgz2013/dsp_save_parser structure."""
        factories = []
        for i in range(planet_count):
            # Power generators
            generators = []
            for g in range(4):
                gen = MagicMock()
                gen.id = g + 1
                gen.genEnergyPerTick = power_gen_per_tick // 4
                generators.append(gen)

            # Power consumers
            consumers = []
            for c in range(assemblers_per_planet):
                con = MagicMock()
                con.id = c + 1
                con.workEnergyPerTick = power_con_per_tick // assemblers_per_planet
                consumers.append(con)

            # Accumulators
            acc = MagicMock()
            acc.id = 1
            acc.curEnergy = 50_000_000
            acc.maxEnergy = 100_000_000
            accumulators = [acc]

            power_system = MagicMock()
            power_system.genPool = generators
            power_system.consumerPool = consumers
            power_system.accPool = accumulators

            # Assemblers - use spec to prevent MagicMock from auto-creating attrs
            assembler_pool = []
            for a in range(assemblers_per_planet):
                asm = MagicMock(spec=['id', 'recipeId'])
                asm.id = a + 1
                asm.recipeId = (a % 5) + 1  # Cycle through recipes 1-5
                assembler_pool.append(asm)

            factory_system = MagicMock()
            factory_system.assemblerPool = assembler_pool

            factory = MagicMock()
            factory.planetId = i + 1
            factory.powerSystem = power_system
            factory.factorySystem = factory_system

            factories.append(factory)

        game_data = MagicMock()
        game_data.factories = factories
        # statistics is accessed but _merge_production_stats is a no-op
        game_data.statistics = None

        game_save = MagicMock()
        game_save.gameData = game_data
        game_save.majorGameVersion = 0
        game_save.minorGameVersion = 10
        game_save.releaseGameVersion = 33

        return game_save

    def test_save_data_power_extraction(self):
        """from_save_data extracts power metrics correctly."""
        game_save = self._make_mock_game_save(
            power_gen_per_tick=2_000_000,
            power_con_per_tick=1_000_000,
        )
        state = FactoryState.from_save_data(game_save)

        assert len(state.planets) == 1
        planet = state.planets[1]
        assert planet.power is not None

        # 2_000_000 * 60 / 1_000_000 = 120 MW
        assert planet.power.generation_mw == pytest.approx(120.0, rel=0.01)
        # 1_000_000 * 60 / 1_000_000 = 60 MW
        assert planet.power.consumption_mw == pytest.approx(60.0, rel=0.01)
        assert planet.power.surplus_mw == pytest.approx(60.0, rel=0.01)

    def test_save_data_accumulator_extraction(self):
        """from_save_data extracts accumulator charge."""
        game_save = self._make_mock_game_save()
        state = FactoryState.from_save_data(game_save)
        planet = state.planets[1]

        assert planet.power is not None
        assert planet.power.accumulator_charge_percent == 50.0

    def test_save_data_assembler_extraction(self):
        """from_save_data extracts assembler metrics."""
        game_save = self._make_mock_game_save(assemblers_per_planet=10)
        state = FactoryState.from_save_data(game_save)
        planet = state.planets[1]

        assert len(planet.assemblers) == 10
        # Check recipe IDs were extracted
        recipe_ids = {a.recipe_id for a in planet.assemblers}
        assert 1 in recipe_ids

    def test_save_data_production_rates_calculated(self):
        """
        FIXED (Gap 2): from_save_data now calculates production rates from recipe DB.

        Production rates are calculated using recipe database lookup:
        theoretical_max = recipe.items_per_minute(building_speed)
        production_rate = theoretical_max * speed_multiplier
        """
        game_save = self._make_mock_game_save(assemblers_per_planet=5)
        state = FactoryState.from_save_data(game_save)
        planet = state.planets[1]

        for asm in planet.assemblers:
            # Production rates are now calculated from recipe DB
            assert asm.theoretical_max > 0.0, (
                f"theoretical_max should be calculated from recipe DB for recipe {asm.recipe_id}"
            )
            # Without explicit speed attribute, production_rate = theoretical_max * 1.0
            assert asm.production_rate > 0.0, (
                f"production_rate should be calculated for recipe {asm.recipe_id}"
            )
            assert asm.production_rate == pytest.approx(asm.theoretical_max, rel=0.01), (
                "Without speed override, production_rate should equal theoretical_max"
            )

    def test_save_data_no_production_stats_when_none(self):
        """
        When statistics is None, _merge_production_stats does nothing.
        Production dict stays empty when no stats available.
        """
        game_save = self._make_mock_game_save()
        # statistics is None in the mock
        state = FactoryState.from_save_data(game_save)
        planet = state.planets[1]

        # No production items populated because statistics is None
        assert len(planet.production) == 0

    def test_save_data_with_production_stats(self):
        """
        FIXED (Gap 3): _merge_production_stats now extracts historical rates.

        When statistics.production.factoryStatPool contains ProductStat entries,
        they are merged into planet.production with calculated rates.
        """
        game_save = self._make_mock_game_save(assemblers_per_planet=5)

        # Build mock statistics with production data
        product_stat_1 = MagicMock(spec=['itemId', 'total', 'count'])
        product_stat_1.itemId = 1101  # Iron Ingot
        # total[2] = produced in 10-min window, total[3] = consumed in 10-min window
        product_stat_1.total = [600, 300, 6000, 3000, 36000, 18000, 100000, 50000, 0, 0, 0, 0, 0, 0]
        product_stat_1.count = [10] * 7200  # rolling buffer

        product_stat_2 = MagicMock(spec=['itemId', 'total', 'count'])
        product_stat_2.itemId = 1102  # Copper Ingot
        product_stat_2.total = [300, 200, 3000, 2000, 18000, 12000, 50000, 30000, 0, 0, 0, 0, 0, 0]
        product_stat_2.count = [5] * 7200

        factory_stat = MagicMock(spec=['productPool'])
        factory_stat.productPool = [product_stat_1, product_stat_2]

        production_stats = MagicMock(spec=['factoryStatPool'])
        production_stats.factoryStatPool = [factory_stat]

        statistics = MagicMock(spec=['production'])
        statistics.production = production_stats

        game_save.gameData.statistics = statistics

        state = FactoryState.from_save_data(game_save)
        planet = state.planets[1]

        # Production stats should now be populated
        assert len(planet.production) >= 2
        assert "iron-ingot" in planet.production
        assert "copper-ingot" in planet.production

        # Rates should be calculated from 10-min window totals
        iron = planet.production["iron-ingot"]
        assert iron.production_rate == pytest.approx(600.0, rel=0.01)  # 6000 / 10
        assert iron.consumption_rate == pytest.approx(300.0, rel=0.01)  # 3000 / 10
        assert iron.net_rate == pytest.approx(300.0, rel=0.01)

    def test_save_data_multi_planet(self):
        """from_save_data handles multiple planets."""
        game_save = self._make_mock_game_save(planet_count=3)
        state = FactoryState.from_save_data(game_save)
        assert len(state.planets) == 3

    def test_save_data_analyzer_with_mock(self):
        """Analyzers produce results from save file data (limited)."""
        game_save = self._make_mock_game_save(
            assemblers_per_planet=20,
            power_gen_per_tick=500_000,
            power_con_per_tick=1_500_000,
        )
        state = FactoryState.from_save_data(game_save)

        # Power analysis should work (power metrics are extracted)
        analyzer = PowerAnalyzer()
        import asyncio
        result = asyncio.get_event_loop().run_until_complete(analyzer.analyze(state))

        assert result["summary"]["net_surplus_mw"] < 0
        assert result["summary"]["planets_with_deficit"] == 1


# ---------------------------------------------------------------------------
# Tests: Edge Cases & Robustness
# ---------------------------------------------------------------------------

class TestEdgeCases:
    """Edge cases and robustness checks."""

    def test_zero_assemblers(self):
        """All analyzers handle zero assemblers."""
        state = FactoryState(
            timestamp=datetime.now(),
            planets={1: PlanetState(planet_id=1)},
        )
        analyzer = BottleneckAnalyzer()
        import asyncio
        result = asyncio.get_event_loop().run_until_complete(analyzer.analyze(state))
        assert result["bottlenecks_found"] == 0

    def test_massive_factory(self):
        """Parser handles large factories without crashing."""
        snapshot = make_metrics_snapshot(
            planet_count=5,
            assemblers_per_planet=100,
            belts_per_planet=50,
        )
        state = FactoryState.from_realtime_data(snapshot)
        assert len(state.planets) == 5
        total_assemblers = sum(len(p.assemblers) for p in state.planets.values())
        assert total_assemblers == 500

    def test_malformed_json_fields(self):
        """Parser handles unexpected/missing JSON fields gracefully."""
        snapshot = {
            "timestamp": time.time(),
            "planets": {
                "1": {
                    "planetId": 1,
                    # Missing planetName, power, production, belts
                }
            },
        }
        state = FactoryState.from_realtime_data(snapshot)
        assert len(state.planets) == 1
        planet = state.planets[1]
        assert planet.power is None
        assert len(planet.assemblers) == 0

    def test_negative_production_rate(self):
        """Parser handles negative production rates."""
        snapshot = {
            "timestamp": time.time(),
            "planets": {
                "1": {
                    "planetId": 1,
                    "planetName": "Weird",
                    "production": [
                        {
                            "assemblerId": 1,
                            "recipeId": 1,
                            "protoId": 1101,
                            "productionRate": -5.0,
                            "inputStarved": True,
                            "outputBlocked": False,
                            "powerLevel": 0.0,
                        }
                    ],
                    "belts": [],
                }
            },
        }
        state = FactoryState.from_realtime_data(snapshot)
        planet = state.planets[1]
        assert len(planet.assemblers) == 1
        assert planet.assemblers[0].production_rate == -5.0
