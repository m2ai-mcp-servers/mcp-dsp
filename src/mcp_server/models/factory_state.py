"""Data models for factory state representation."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, TYPE_CHECKING
import logging

if TYPE_CHECKING:
    from ..utils.recipe_database import RecipeDatabase

logger = logging.getLogger(__name__)

# Energy conversion: DSP uses energy per tick, 60 ticks = 1 second
# 1 MW = 1,000,000 J/s = 1,000,000 / 60 J/tick ≈ 16,666.67 J/tick
ENERGY_PER_TICK_TO_MW = 60 / 1_000_000


@dataclass
class ItemMetrics:
    """Production metrics for a specific item."""

    item_name: str
    production_rate: float  # items/min
    consumption_rate: float  # items/min
    current_storage: int
    net_rate: float = field(init=False)

    def __post_init__(self) -> None:
        self.net_rate = self.production_rate - self.consumption_rate


@dataclass
class AssemblerMetrics:
    """Metrics for individual assembler/smelter."""

    assembler_id: int
    recipe_id: int
    production_rate: float
    theoretical_max: float
    input_starved: bool = False
    output_blocked: bool = False
    efficiency: float = field(init=False)

    def __post_init__(self) -> None:
        self.efficiency = (
            (self.production_rate / self.theoretical_max * 100)
            if self.theoretical_max > 0
            else 0
        )


@dataclass
class PowerMetrics:
    """Power grid metrics for a planet."""

    generation_mw: float
    consumption_mw: float
    accumulator_charge_percent: float = 0.0
    surplus_mw: float = field(init=False)

    def __post_init__(self) -> None:
        self.surplus_mw = self.generation_mw - self.consumption_mw


@dataclass
class BeltMetrics:
    """Belt throughput metrics."""

    belt_id: int
    item_type: str
    throughput: float  # items/sec
    max_throughput: float  # items/sec (based on tier)
    saturation_percent: float = field(init=False)

    def __post_init__(self) -> None:
        self.saturation_percent = (
            (self.throughput / self.max_throughput * 100) if self.max_throughput > 0 else 0
        )


@dataclass
class PlanetState:
    """Complete state for a single planet."""

    planet_id: int
    planet_name: str = ""
    production: Dict[str, ItemMetrics] = field(default_factory=dict)
    assemblers: List[AssemblerMetrics] = field(default_factory=list)
    power: Optional[PowerMetrics] = None
    belts: List[BeltMetrics] = field(default_factory=list)


@dataclass
class FactoryState:
    """Complete factory state across all planets."""

    timestamp: datetime
    planets: Dict[int, PlanetState] = field(default_factory=dict)

    @classmethod
    def from_realtime_data(cls, data: dict) -> "FactoryState":
        """
        Construct FactoryState from real-time plugin data.

        The C# plugin sends JSON with lowercase property names (via Newtonsoft.Json).
        Example structure:
        {
            "timestamp": 1234567890,
            "gameTick": 12345,
            "planets": {
                "1": {
                    "planetId": 1,
                    "planetName": "Planet Name",
                    "power": { ... },
                    "production": [ ... ],
                    "belts": [ ... ]
                }
            }
        }
        """
        planets: Dict[int, PlanetState] = {}

        # Handle both "planets" (new C# format) and "Planets" (legacy)
        planets_data = data.get("planets", data.get("Planets", {}))

        for planet_id_str, planet_data in planets_data.items():
            planet_id = int(planet_id_str)
            planet_state = PlanetState(
                planet_id=planet_id,
                planet_name=planet_data.get("planetName", planet_data.get("PlanetName", ""))
            )

            # Parse power metrics (new C# format uses lowercase)
            power_data = planet_data.get("power", planet_data.get("Power"))
            if power_data:
                # C# sends both raw energy per tick AND calculated MW values
                # Prefer the calculated MW values if available
                generation_mw = power_data.get("generationMW", power_data.get("GenerationMW", 0))
                consumption_mw = power_data.get("consumptionMW", power_data.get("ConsumptionMW", 0))
                acc_percent = power_data.get("accumulatorPercent", power_data.get("AccumulatorPercent", 0))

                planet_state.power = PowerMetrics(
                    generation_mw=generation_mw,
                    consumption_mw=consumption_mw,
                    accumulator_charge_percent=acc_percent,
                )

            # Parse production metrics (new C# format)
            production_list = planet_data.get("production", planet_data.get("Production", []))
            for prod in production_list:
                # Map recipeId/protoId to item name (TODO: use recipe database)
                recipe_id = prod.get("recipeId", prod.get("RecipeId", 0))
                proto_id = prod.get("protoId", prod.get("ProtoId", 0))
                item_name = f"recipe_{recipe_id}" if recipe_id > 0 else f"item_{proto_id}"

                # Check for legacy format with ItemName
                if "ItemName" in prod or "itemName" in prod:
                    item_name = prod.get("itemName", prod.get("ItemName", item_name))

                production_rate = prod.get("productionRate", prod.get("ProductionRate", 0))
                items_produced = prod.get("itemsProduced", prod.get("ItemsProduced", 0))

                # Handle legacy format with ConsumptionRate in Production list
                consumption_rate = prod.get("consumptionRate", prod.get("ConsumptionRate", 0))
                storage = prod.get("storage", prod.get("Storage", items_produced))

                # Store assembler-level metrics
                assembler_id = prod.get("assemblerId", prod.get("AssemblerId", 0))
                input_starved = prod.get("inputStarved", prod.get("InputStarved", False))
                output_blocked = prod.get("outputBlocked", prod.get("OutputBlocked", False))
                power_level = prod.get("powerLevel", prod.get("PowerLevel", 1.0))

                # Add to production dict (aggregate by item/recipe)
                if item_name not in planet_state.production:
                    planet_state.production[item_name] = ItemMetrics(
                        item_name=item_name,
                        production_rate=production_rate,
                        consumption_rate=consumption_rate,
                        current_storage=storage,
                    )
                else:
                    # Aggregate production from multiple assemblers
                    existing = planet_state.production[item_name]
                    planet_state.production[item_name] = ItemMetrics(
                        item_name=item_name,
                        production_rate=existing.production_rate + production_rate,
                        consumption_rate=existing.consumption_rate + consumption_rate,
                        current_storage=existing.current_storage + storage,
                    )

                # Store assembler metrics
                if assembler_id > 0:
                    planet_state.assemblers.append(AssemblerMetrics(
                        assembler_id=assembler_id,
                        recipe_id=recipe_id,
                        production_rate=production_rate,
                        theoretical_max=0,  # TODO: Get from recipe database
                        input_starved=input_starved,
                        output_blocked=output_blocked,
                    ))

            # Parse belt metrics (new C# format)
            belts_list = planet_data.get("belts", planet_data.get("Belts", []))
            for belt in belts_list:
                belt_id = belt.get("beltId", belt.get("BeltId", 0))
                item_type = belt.get("itemType", belt.get("ItemType", 0))
                throughput = belt.get("throughput", belt.get("Throughput", 0))
                max_throughput = belt.get("maxThroughput", belt.get("MaxThroughput", 30))

                if belt_id > 0:
                    planet_state.belts.append(BeltMetrics(
                        belt_id=belt_id,
                        item_type=f"item_{item_type}",  # TODO: Map to item name
                        throughput=throughput,
                        max_throughput=max_throughput,
                    ))

            planets[planet_id] = planet_state

        # Handle timestamp (lowercase from C#, uppercase from legacy)
        timestamp_val = data.get("timestamp", data.get("Timestamp", 0))
        if isinstance(timestamp_val, (int, float)) and timestamp_val > 0:
            timestamp = datetime.fromtimestamp(timestamp_val)
        else:
            timestamp = datetime.now()

        return cls(
            timestamp=timestamp,
            planets=planets,
        )

    @classmethod
    def from_save_data(cls, game_save: Any) -> "FactoryState":
        """
        Construct FactoryState from parsed GameSave object.

        Args:
            game_save: GameSave object from dsp_save_parser

        Returns:
            FactoryState with extracted factory data
        """
        planets: Dict[int, PlanetState] = {}

        try:
            game_data = game_save.gameData
            factories = game_data.factories if hasattr(game_data, 'factories') else []

            for factory in factories:
                if not hasattr(factory, 'planetId'):
                    continue

                planet_id = int(factory.planetId)
                planet_state = PlanetState(planet_id=planet_id)

                # Extract power metrics
                if hasattr(factory, 'powerSystem'):
                    planet_state.power = cls._extract_power_metrics(factory.powerSystem)

                # Extract assembler metrics
                if hasattr(factory, 'factorySystem'):
                    planet_state.assemblers = cls._extract_assembler_metrics(
                        factory.factorySystem
                    )

                planets[planet_id] = planet_state
                logger.debug(f"Processed planet {planet_id}")

            # Extract production statistics if available
            if hasattr(game_data, 'statistics'):
                cls._merge_production_stats(planets, game_data.statistics)

        except Exception as e:
            logger.error(f"Error parsing save data: {e}")
            raise

        return cls(
            timestamp=datetime.now(),
            planets=planets,
        )

    @staticmethod
    def _extract_power_metrics(power_system: Any) -> PowerMetrics:
        """Extract power metrics from PowerSystem."""
        total_generation = 0.0
        total_consumption = 0.0
        accumulator_current = 0
        accumulator_max = 0

        # Sum up generator output
        if hasattr(power_system, 'genPool'):
            for gen in power_system.genPool:
                if hasattr(gen, 'genEnergyPerTick') and hasattr(gen, 'id') and gen.id > 0:
                    total_generation += float(gen.genEnergyPerTick)

        # Sum up consumer demand
        if hasattr(power_system, 'consumerPool'):
            for consumer in power_system.consumerPool:
                if hasattr(consumer, 'workEnergyPerTick') and hasattr(consumer, 'id') and consumer.id > 0:
                    total_consumption += float(consumer.workEnergyPerTick)

        # Sum up accumulator charge
        if hasattr(power_system, 'accPool'):
            for acc in power_system.accPool:
                if hasattr(acc, 'curEnergy') and hasattr(acc, 'maxEnergy') and hasattr(acc, 'id') and acc.id > 0:
                    accumulator_current += int(acc.curEnergy)
                    accumulator_max += int(acc.maxEnergy)

        # Convert to MW
        generation_mw = total_generation * ENERGY_PER_TICK_TO_MW
        consumption_mw = total_consumption * ENERGY_PER_TICK_TO_MW

        # Calculate accumulator percentage
        acc_percent = (accumulator_current / accumulator_max * 100) if accumulator_max > 0 else 0.0

        return PowerMetrics(
            generation_mw=generation_mw,
            consumption_mw=consumption_mw,
            accumulator_charge_percent=acc_percent,
        )

    @staticmethod
    def _extract_assembler_metrics(factory_system: Any) -> List[AssemblerMetrics]:
        """Extract assembler metrics from FactorySystem.

        Calculates production rates from the recipe database and assembler speed.
        DSP assemblers store speed as an integer where 10000 = 1x speed.
        Input starvation and output blocking are detected from buffer states.
        """
        from ..utils.recipe_database import get_recipe_database

        assemblers: List[AssemblerMetrics] = []

        if not hasattr(factory_system, 'assemblerPool'):
            return assemblers

        recipe_db = get_recipe_database()

        for assembler in factory_system.assemblerPool:
            if not hasattr(assembler, 'id') or assembler.id <= 0:
                continue
            if not hasattr(assembler, 'recipeId') or assembler.recipeId <= 0:
                continue

            recipe_id = int(assembler.recipeId)
            recipe = recipe_db.get_recipe(recipe_id)

            # Calculate production rate from recipe and assembler speed
            # DSP assemblers store speed as int where 10000 = 1x multiplier
            speed_multiplier = 1.0
            raw_speed = getattr(assembler, 'speed', None)
            if isinstance(raw_speed, (int, float)) and raw_speed > 0:
                speed_multiplier = float(raw_speed) / 10000.0
            else:
                raw_speed = getattr(assembler, 'speedOverride', None)
                if isinstance(raw_speed, (int, float)) and raw_speed > 0:
                    speed_multiplier = float(raw_speed) / 10000.0

            theoretical_max = 0.0
            production_rate = 0.0
            if recipe:
                # Get building speed for this recipe's building type
                building_speed = recipe_db.get_building_speed(recipe.building)
                # Theoretical max = recipe rate * building speed
                theoretical_max = recipe.items_per_minute(building_speed)
                # Actual production = theoretical * assembler speed multiplier
                production_rate = theoretical_max * speed_multiplier

            # Detect input starvation from input buffer state
            input_starved = False
            raw_served = getattr(assembler, 'served', None)
            raw_needs = getattr(assembler, 'needs', None)
            if isinstance(raw_served, (list, tuple)) and isinstance(raw_needs, (list, tuple)):
                # served/needs arrays track whether each input slot has items
                try:
                    if raw_needs and any(isinstance(n, (int, float)) and n > 0 for n in raw_needs):
                        input_starved = any(
                            (isinstance(s, (int, float)) and s == 0 and
                             isinstance(n, (int, float)) and n > 0)
                            for s, n in zip(raw_served, raw_needs)
                        )
                except (TypeError, ValueError):
                    pass
            # Fallback: if speed is explicitly set and very low, likely starved
            if not input_starved and isinstance(getattr(assembler, 'speed', None), (int, float)):
                if speed_multiplier < 0.3 and speed_multiplier > 0:
                    input_starved = True

            # Detect output blocking from output buffer
            output_blocked = False
            raw_produced = getattr(assembler, 'produced', None)
            raw_max_output = getattr(assembler, 'productOutputMax', None)
            if isinstance(raw_produced, (list, tuple)) and isinstance(raw_max_output, (list, tuple)):
                try:
                    output_blocked = any(
                        (isinstance(p, (int, float)) and isinstance(m, (int, float))
                         and p >= m and m > 0)
                        for p, m in zip(raw_produced, raw_max_output)
                    )
                except (TypeError, ValueError):
                    pass

            assemblers.append(AssemblerMetrics(
                assembler_id=int(assembler.id),
                recipe_id=recipe_id,
                production_rate=production_rate,
                theoretical_max=theoretical_max,
                input_starved=input_starved,
                output_blocked=output_blocked,
            ))

        return assemblers

    @staticmethod
    def _merge_production_stats(
        planets: Dict[int, "PlanetState"],
        statistics: Any,
    ) -> None:
        """Merge production statistics into planet states.

        The statistics object (GameStatData) contains:
        - statistics.production (ProductionStatistics)
          - factoryStatPool[] (FactoryProductionStat per factory)
            - productPool[] (ProductStat per item)
              - itemId: the item ID
              - total[]: accumulated totals across time windows
                - total[0]: produced (1-min window)
                - total[1]: consumed (1-min window)
                - total[2]: produced (10-min window)
                - total[3]: consumed (10-min window)
                - total[4]: produced (1-hour window)
                - total[5]: consumed (1-hour window)
                - total[6]: produced (total)
                - total[7]: consumed (total)
              - count[]: rolling time-series (7200 entries, 10s intervals)
              - cursor[]: cursor positions per time window

        We extract per-item production/consumption rates and merge them into
        the planet.production dict.
        """
        from ..utils.recipe_database import get_recipe_database

        if statistics is None:
            return

        # Navigate to ProductionStatistics
        production_stats = None
        if hasattr(statistics, 'production'):
            production_stats = statistics.production
        elif hasattr(statistics, 'statistics'):
            production_stats = statistics.statistics
        if production_stats is None:
            return

        factory_stat_pool = getattr(production_stats, 'factoryStatPool', None)
        if factory_stat_pool is None or not isinstance(factory_stat_pool, (list, tuple)):
            return

        recipe_db = get_recipe_database()

        # Map factory index to planet_id -- factories are in the same order as planets
        planet_ids = sorted(planets.keys())

        for factory_idx, factory_stat in enumerate(factory_stat_pool):
            if factory_idx >= len(planet_ids):
                break

            planet_id = planet_ids[factory_idx]
            planet = planets[planet_id]

            product_pool = getattr(factory_stat, 'productPool', None)
            if product_pool is None or not isinstance(product_pool, (list, tuple)):
                continue

            for product_stat in product_pool:
                item_id_raw = getattr(product_stat, 'itemId', None)
                if not isinstance(item_id_raw, (int,)) or item_id_raw <= 0:
                    continue

                item_id = int(item_id_raw)
                item_name = recipe_db.get_item_name(item_id)

                # Extract totals -- prefer 10-minute window for rate calculation
                total = getattr(product_stat, 'total', None)
                if total is None or not isinstance(total, (list, tuple)) or len(total) < 4:
                    continue

                # Use 10-minute window totals for more stable rates
                # total[2] = produced in 10-min window, total[3] = consumed in 10-min window
                produced_10min = 0
                consumed_10min = 0
                try:
                    produced_10min = int(total[2]) if isinstance(total[2], (int, float)) else 0
                    consumed_10min = int(total[3]) if isinstance(total[3], (int, float)) else 0
                except (TypeError, ValueError, IndexError):
                    pass

                # Convert to per-minute rates (10-min window / 10)
                production_rate = produced_10min / 10.0 if produced_10min > 0 else 0.0
                consumption_rate = consumed_10min / 10.0 if consumed_10min > 0 else 0.0

                # Get current storage from count array (last entry) or from total
                current_storage = 0
                count = getattr(product_stat, 'count', None)
                if isinstance(count, (list, tuple)) and len(count) > 0:
                    try:
                        last_val = count[-1]
                        if isinstance(last_val, (int, float)):
                            current_storage = int(last_val)
                    except (TypeError, ValueError, IndexError):
                        pass

                # Merge into planet production
                if item_name in planet.production:
                    # Update existing entry with stats data
                    existing = planet.production[item_name]
                    # Prefer stats rates if they're non-zero (more accurate than assembler calc)
                    if production_rate > 0 or consumption_rate > 0:
                        planet.production[item_name] = ItemMetrics(
                            item_name=item_name,
                            production_rate=production_rate,
                            consumption_rate=consumption_rate,
                            current_storage=max(existing.current_storage, current_storage),
                        )
                else:
                    # Add new entry from stats
                    if production_rate > 0 or consumption_rate > 0 or current_storage > 0:
                        planet.production[item_name] = ItemMetrics(
                            item_name=item_name,
                            production_rate=production_rate,
                            consumption_rate=consumption_rate,
                            current_storage=current_storage,
                        )
