"""
Mock DSP save file structures for testing.

Creates realistic GameSave-like objects that match the structure
produced by qhgz2013/dsp_save_parser when parsing actual .dsv files.

Usage:
    from tests.fixtures.mock_save import create_mock_game_save
    game_save = create_mock_game_save(planets=2, assemblers_per_planet=20)
    state = FactoryState.from_save_data(game_save)
"""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class MockGenerator:
    """Simulates a power generator in the save file."""
    id: int = 0
    genEnergyPerTick: int = 0


@dataclass
class MockConsumer:
    """Simulates a power consumer in the save file."""
    id: int = 0
    workEnergyPerTick: int = 0


@dataclass
class MockAccumulator:
    """Simulates an energy accumulator in the save file."""
    id: int = 0
    curEnergy: int = 0
    maxEnergy: int = 0


@dataclass
class MockPowerSystem:
    """Simulates a planet's power system."""
    genPool: List[MockGenerator] = field(default_factory=list)
    consumerPool: List[MockConsumer] = field(default_factory=list)
    accPool: List[MockAccumulator] = field(default_factory=list)


@dataclass
class MockAssembler:
    """Simulates an assembler/smelter in the save file.

    Attributes:
        id: Assembler ID (>0 for valid assemblers)
        recipeId: Recipe being produced (>0 for active assemblers)
        speed: Speed multiplier (10000 = 1x, 7500 = 0.75x, etc.)
        served: List of served input counts per slot
        needs: List of needed input counts per slot
        produced: List of produced output counts per slot
        productOutputMax: Max output buffer per slot
    """
    id: int = 0
    recipeId: int = 0
    speed: int = 10000  # 1x speed
    served: Optional[List[int]] = None
    needs: Optional[List[int]] = None
    produced: Optional[List[int]] = None
    productOutputMax: Optional[List[int]] = None


@dataclass
class MockFactorySystem:
    """Simulates a planet's factory system."""
    assemblerPool: List[MockAssembler] = field(default_factory=list)


@dataclass
class MockFactory:
    """Simulates a factory (one per planet)."""
    planetId: int = 0
    powerSystem: Optional[MockPowerSystem] = None
    factorySystem: Optional[MockFactorySystem] = None


@dataclass
class MockProductStat:
    """Simulates per-item production statistics.

    total[] indices:
        0: produced (1-min window)
        1: consumed (1-min window)
        2: produced (10-min window)
        3: consumed (10-min window)
        4: produced (1-hour window)
        5: consumed (1-hour window)
        6: produced (total)
        7: consumed (total)
    """
    itemId: int = 0
    total: List[int] = field(default_factory=lambda: [0] * 14)
    count: List[int] = field(default_factory=lambda: [0] * 7200)


@dataclass
class MockFactoryProductionStat:
    """Production statistics for a single factory/planet."""
    productPool: List[MockProductStat] = field(default_factory=list)


@dataclass
class MockProductionStatistics:
    """Top-level production statistics."""
    factoryStatPool: List[MockFactoryProductionStat] = field(default_factory=list)


@dataclass
class MockGameStatData:
    """Game statistics data."""
    production: Optional[MockProductionStatistics] = None


@dataclass
class MockGameData:
    """Top-level game data."""
    factories: List[MockFactory] = field(default_factory=list)
    statistics: Optional[MockGameStatData] = None


@dataclass
class MockGameSave:
    """Simulates the top-level GameSave object from dsp_save_parser."""
    gameData: Optional[MockGameData] = None
    majorGameVersion: int = 0
    minorGameVersion: int = 10
    releaseGameVersion: int = 33


def create_mock_game_save(
    planets: int = 1,
    assemblers_per_planet: int = 10,
    power_gen_mw: float = 100.0,
    power_con_mw: float = 80.0,
    accumulator_charge_pct: float = 50.0,
    include_statistics: bool = True,
    starved_ratio: float = 0.0,
    blocked_ratio: float = 0.0,
    speed_override: Optional[int] = None,
) -> MockGameSave:
    """Create a realistic mock GameSave for testing.

    Args:
        planets: Number of planets
        assemblers_per_planet: Assemblers per planet
        power_gen_mw: Power generation in MW per planet
        power_con_mw: Power consumption in MW per planet
        accumulator_charge_pct: Accumulator charge percentage
        include_statistics: Include production statistics
        starved_ratio: Fraction of assemblers with input starvation (0-1)
        blocked_ratio: Fraction of assemblers with blocked output (0-1)
        speed_override: Override speed for all assemblers (default: 10000 = 1x)

    Returns:
        MockGameSave ready for FactoryState.from_save_data()
    """
    # Convert MW to energy-per-tick: MW / (60 / 1_000_000) = MW * 1_000_000 / 60
    gen_per_tick = int(power_gen_mw * 1_000_000 / 60)
    con_per_tick = int(power_con_mw * 1_000_000 / 60)

    # Recipe IDs to cycle through (these exist in recipes.json)
    recipe_ids = [1, 2, 3, 4, 5]  # Iron, Copper, Stone, Energetic Graphite, High-Purity Silicon

    factories = []
    factory_stats = []

    for planet_idx in range(planets):
        planet_id = planet_idx + 1

        # Power system
        gens_per_planet = 4
        cons_per_planet = assemblers_per_planet
        gen_per_unit = gen_per_tick // gens_per_planet

        generators = [
            MockGenerator(id=g + 1, genEnergyPerTick=gen_per_unit)
            for g in range(gens_per_planet)
        ]
        consumers = [
            MockConsumer(id=c + 1, workEnergyPerTick=con_per_tick // cons_per_planet)
            for c in range(cons_per_planet)
        ]

        acc_max = 100_000_000
        acc_current = int(acc_max * accumulator_charge_pct / 100)
        accumulators = [MockAccumulator(id=1, curEnergy=acc_current, maxEnergy=acc_max)]

        power_system = MockPowerSystem(
            genPool=generators,
            consumerPool=consumers,
            accPool=accumulators,
        )

        # Assemblers
        assembler_pool = []
        for a in range(assemblers_per_planet):
            recipe_id = recipe_ids[a % len(recipe_ids)]
            speed = speed_override if speed_override is not None else 10000

            # Input starvation simulation
            served = None
            needs = None
            if a < int(assemblers_per_planet * starved_ratio):
                served = [0, 0]  # No inputs served
                needs = [1, 1]   # But inputs needed
                speed = 0  # Stalled

            # Output blocking simulation
            produced = None
            product_output_max = None
            if (not served) and a < int(assemblers_per_planet * (starved_ratio + blocked_ratio)):
                produced = [50, 0]
                product_output_max = [50, 0]  # Output buffer full

            assembler_pool.append(MockAssembler(
                id=a + 1,
                recipeId=recipe_id,
                speed=speed,
                served=served,
                needs=needs,
                produced=produced,
                productOutputMax=product_output_max,
            ))

        factory_system = MockFactorySystem(assemblerPool=assembler_pool)

        factories.append(MockFactory(
            planetId=planet_id,
            powerSystem=power_system,
            factorySystem=factory_system,
        ))

        # Production statistics for this factory
        if include_statistics:
            # Map item IDs for the recipes used
            item_ids_by_recipe = {
                1: 1101,  # Iron Ingot
                2: 1102,  # Copper Ingot  (note: this is actually copper-ingot in item_ids)
                3: 1105,  # Stone Brick
                4: 1106,  # Energetic Graphite
                5: 1103,  # High-Purity Silicon
            }

            product_stats = []
            for recipe_id in set(recipe_ids[:assemblers_per_planet]):
                item_id = item_ids_by_recipe.get(recipe_id, 0)
                if item_id == 0:
                    continue

                # Simulate production/consumption data
                # Count how many assemblers run this recipe
                asm_count = sum(1 for a in assembler_pool if a.recipeId == recipe_id)
                base_rate = asm_count * 60  # 60 items/min per assembler (rough)

                total = [0] * 14
                total[0] = base_rate           # 1-min produced
                total[1] = int(base_rate * 0.8)  # 1-min consumed
                total[2] = base_rate * 10      # 10-min produced
                total[3] = int(base_rate * 0.8) * 10  # 10-min consumed
                total[4] = base_rate * 60      # 1-hour produced
                total[5] = int(base_rate * 0.8) * 60
                total[6] = base_rate * 600     # total produced
                total[7] = int(base_rate * 0.8) * 600

                product_stats.append(MockProductStat(
                    itemId=item_id,
                    total=total,
                    count=[base_rate] * 7200,
                ))

            factory_stats.append(MockFactoryProductionStat(productPool=product_stats))

    # Build statistics
    statistics = None
    if include_statistics and factory_stats:
        statistics = MockGameStatData(
            production=MockProductionStatistics(factoryStatPool=factory_stats)
        )

    game_data = MockGameData(
        factories=factories,
        statistics=statistics,
    )

    return MockGameSave(gameData=game_data)
