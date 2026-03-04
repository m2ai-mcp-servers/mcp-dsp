"""Supply chain advisor -- generates ranked optimization recommendations.

Takes a FactoryState + bottleneck analysis and produces actionable
recommendations for improving factory throughput, power, and logistics.
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

import sys
from pathlib import Path

_src_path = str(Path(__file__).parent.parent)
if _src_path not in sys.path:
    sys.path.insert(0, _src_path)

from mcp_server.models.factory_state import FactoryState, PlanetState
from mcp_server.utils.recipe_database import get_recipe_database, RecipeDatabase

logger = logging.getLogger(__name__)


class RecommendationCategory(Enum):
    """Recommendation categories."""
    PRODUCTION = "production"
    LOGISTICS = "logistics"
    POWER = "power"


class ImplementationEffort(Enum):
    """Estimated implementation effort."""
    TRIVIAL = "trivial"       # < 1 minute: place a few buildings
    LOW = "low"               # 1-5 minutes: small production line change
    MEDIUM = "medium"         # 5-15 minutes: significant rework
    HIGH = "high"             # 15+ minutes: major restructuring


@dataclass
class Recommendation:
    """A ranked optimization recommendation."""
    priority: int  # 1 (highest) to 5 (lowest)
    category: RecommendationCategory
    title: str
    description: str
    estimated_impact: str  # Human-readable impact description
    implementation_effort: ImplementationEffort
    planet_id: Optional[int] = None
    item_name: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "priority": self.priority,
            "category": self.category.value,
            "title": self.title,
            "description": self.description,
            "estimated_impact": self.estimated_impact,
            "implementation_effort": self.implementation_effort.value,
            "planet_id": self.planet_id,
            "item_name": self.item_name,
            "details": self.details,
        }


# Belt tier specs
BELT_TIERS = {
    "mk1": {"throughput": 6, "name": "Mk.I (blue)"},
    "mk2": {"throughput": 12, "name": "Mk.II (green)"},
    "mk3": {"throughput": 30, "name": "Mk.III (yellow)"},
}

# Power generation options
POWER_SOURCES = {
    "thermal": {"mw": 2.16, "name": "Thermal Power Station"},
    "solar": {"mw": 0.36, "name": "Solar Panel"},
    "wind": {"mw": 0.3, "name": "Wind Turbine"},
    "fusion": {"mw": 9.0, "name": "Mini Fusion Power Station"},
    "artificial_sun": {"mw": 75.0, "name": "Artificial Star"},
    "ray_receiver": {"mw": 15.0, "name": "Ray Receiver"},
}


class SupplyChainAdvisor:
    """Generates ranked recommendations for factory optimization.

    Analyzes:
    - Bottleneck severity and root causes
    - Power deficit and generation options
    - Belt saturation and upgrade paths
    - Assembler efficiency and scaling
    """

    def __init__(self) -> None:
        self._db: Optional[RecipeDatabase] = None

    @property
    def db(self) -> RecipeDatabase:
        """Get recipe database (lazy load)."""
        if self._db is None:
            self._db = get_recipe_database()
        return self._db

    def analyze(
        self,
        factory_state: FactoryState,
        bottleneck_results: Optional[Dict[str, Any]] = None,
        power_results: Optional[Dict[str, Any]] = None,
        logistics_results: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Generate ranked recommendations from factory analysis.

        Args:
            factory_state: Current factory state.
            bottleneck_results: Results from BottleneckAnalyzer (optional).
            power_results: Results from PowerAnalyzer (optional).
            logistics_results: Results from LogisticsAnalyzer (optional).

        Returns:
            Dictionary with ranked recommendations.
        """
        recommendations: List[Recommendation] = []

        # Analyze power issues
        recommendations.extend(self._analyze_power(factory_state, power_results))

        # Analyze production bottlenecks
        recommendations.extend(
            self._analyze_bottlenecks(factory_state, bottleneck_results)
        )

        # Analyze logistics
        recommendations.extend(
            self._analyze_logistics(factory_state, logistics_results)
        )

        # Analyze scaling opportunities
        recommendations.extend(self._analyze_scaling(factory_state))

        # Sort by priority (lower = higher priority)
        recommendations.sort(key=lambda r: r.priority)

        return {
            "recommendation_count": len(recommendations),
            "recommendations": [r.to_dict() for r in recommendations],
            "summary": self._generate_summary(recommendations),
        }

    def _analyze_power(
        self,
        factory_state: FactoryState,
        power_results: Optional[Dict[str, Any]],
    ) -> List[Recommendation]:
        """Generate power-related recommendations."""
        recs: List[Recommendation] = []

        for pid, planet in factory_state.planets.items():
            if not planet.power:
                continue

            deficit = planet.power.surplus_mw
            if deficit >= 0:
                # Check if margin is too thin
                if planet.power.consumption_mw > 0:
                    margin_pct = deficit / planet.power.consumption_mw * 100
                    if margin_pct < 10:
                        recs.append(Recommendation(
                            priority=3,
                            category=RecommendationCategory.POWER,
                            title=f"Low power margin on planet {pid}",
                            description=(
                                f"Power surplus is only {margin_pct:.1f}% of consumption "
                                f"({deficit:.1f}MW surplus). "
                                f"Expansion will likely cause deficit."
                            ),
                            estimated_impact=f"Prevents future power crisis",
                            implementation_effort=ImplementationEffort.LOW,
                            planet_id=pid,
                            details={"margin_percent": round(margin_pct, 1)},
                        ))
                continue

            # Power deficit -- recommend generation
            deficit_mw = abs(deficit)
            source, count = self._recommend_power_source(deficit_mw)

            recs.append(Recommendation(
                priority=1,  # Power deficit is highest priority
                category=RecommendationCategory.POWER,
                title=f"Build {count} more {source['name']}(s)",
                description=(
                    f"Planet {pid} has a power deficit of {deficit_mw:.1f}MW. "
                    f"Current generation: {planet.power.generation_mw:.1f}MW, "
                    f"consumption: {planet.power.consumption_mw:.1f}MW."
                ),
                estimated_impact=f"+{count * source['mw']:.1f}MW generation",
                implementation_effort=ImplementationEffort.LOW,
                planet_id=pid,
                details={
                    "deficit_mw": round(deficit_mw, 1),
                    "recommended_source": source["name"],
                    "count_needed": count,
                    "mw_per_unit": source["mw"],
                },
            ))

        return recs

    def _analyze_bottlenecks(
        self,
        factory_state: FactoryState,
        bottleneck_results: Optional[Dict[str, Any]],
    ) -> List[Recommendation]:
        """Generate bottleneck-related recommendations."""
        recs: List[Recommendation] = []

        if not bottleneck_results or "bottlenecks" not in bottleneck_results:
            # Analyze from factory state directly
            return self._analyze_bottlenecks_from_state(factory_state)

        for bn in bottleneck_results.get("bottlenecks", []):
            bn_type = bn.get("type", "unknown")
            item_name = bn.get("item", "Unknown")
            severity = bn.get("severity", 0)
            assembler_count = bn.get("assembler_count", 1)
            recipe_id = bn.get("recipe_id", 0)
            planet_id = bn.get("planet_id")

            if bn_type == "input_starvation":
                upstream = bn.get("upstream_items", [])
                upstream_str = upstream[0] if upstream else "inputs"

                # Calculate how many more assemblers of upstream recipe are needed
                additional = max(1, assembler_count // 3)

                recs.append(Recommendation(
                    priority=2 if severity > 50 else 3,
                    category=RecommendationCategory.PRODUCTION,
                    title=f"Add {additional} more assemblers for {upstream_str}",
                    description=(
                        f"{item_name} production is starved ({severity:.0f}% severity). "
                        f"{assembler_count} assemblers waiting for {upstream_str} input."
                    ),
                    estimated_impact=f"Restore {item_name} throughput to full capacity",
                    implementation_effort=ImplementationEffort.MEDIUM,
                    planet_id=planet_id,
                    item_name=item_name,
                    details={
                        "bottleneck_type": bn_type,
                        "severity": severity,
                        "upstream_item": upstream_str,
                        "additional_assemblers": additional,
                    },
                ))

            elif bn_type == "output_blocked":
                recs.append(Recommendation(
                    priority=3,
                    category=RecommendationCategory.LOGISTICS,
                    title=f"Increase output capacity for {item_name}",
                    description=(
                        f"{item_name} assemblers are output-blocked ({severity:.0f}% severity). "
                        f"Output buffers are full -- downstream isn't consuming fast enough."
                    ),
                    estimated_impact=f"Unblock {assembler_count} assemblers",
                    implementation_effort=ImplementationEffort.MEDIUM,
                    planet_id=planet_id,
                    item_name=item_name,
                    details={
                        "bottleneck_type": bn_type,
                        "severity": severity,
                    },
                ))

            elif bn_type == "low_efficiency":
                recs.append(Recommendation(
                    priority=4,
                    category=RecommendationCategory.PRODUCTION,
                    title=f"Investigate low efficiency for {item_name}",
                    description=(
                        f"{item_name} assemblers running at low efficiency "
                        f"({100 - severity:.0f}%). Check power supply and logistics."
                    ),
                    estimated_impact=f"Potential {severity:.0f}% throughput increase",
                    implementation_effort=ImplementationEffort.LOW,
                    planet_id=planet_id,
                    item_name=item_name,
                    details={
                        "bottleneck_type": bn_type,
                        "severity": severity,
                    },
                ))

        return recs

    def _analyze_bottlenecks_from_state(
        self, factory_state: FactoryState
    ) -> List[Recommendation]:
        """Analyze bottlenecks directly from factory state when no analyzer results available."""
        recs: List[Recommendation] = []

        for pid, planet in factory_state.planets.items():
            starved = [a for a in planet.assemblers if a.input_starved]
            blocked = [a for a in planet.assemblers if a.output_blocked]

            if len(starved) > len(planet.assemblers) * 0.2 and planet.assemblers:
                pct = len(starved) / len(planet.assemblers) * 100
                recs.append(Recommendation(
                    priority=2,
                    category=RecommendationCategory.PRODUCTION,
                    title=f"Address input starvation on planet {pid}",
                    description=(
                        f"{len(starved)}/{len(planet.assemblers)} assemblers "
                        f"({pct:.0f}%) are input-starved."
                    ),
                    estimated_impact="Restore production throughput",
                    implementation_effort=ImplementationEffort.MEDIUM,
                    planet_id=pid,
                ))

            if len(blocked) > len(planet.assemblers) * 0.2 and planet.assemblers:
                pct = len(blocked) / len(planet.assemblers) * 100
                recs.append(Recommendation(
                    priority=3,
                    category=RecommendationCategory.LOGISTICS,
                    title=f"Clear output blockages on planet {pid}",
                    description=(
                        f"{len(blocked)}/{len(planet.assemblers)} assemblers "
                        f"({pct:.0f}%) are output-blocked."
                    ),
                    estimated_impact="Unblock production lines",
                    implementation_effort=ImplementationEffort.MEDIUM,
                    planet_id=pid,
                ))

        return recs

    def _analyze_logistics(
        self,
        factory_state: FactoryState,
        logistics_results: Optional[Dict[str, Any]],
    ) -> List[Recommendation]:
        """Generate logistics-related recommendations."""
        recs: List[Recommendation] = []

        if not logistics_results:
            return recs

        for belt in logistics_results.get("saturated_belts", []):
            item = belt.get("item", "Unknown")
            saturation = belt.get("saturation", 0)
            max_tp = belt.get("max_throughput", 6)
            planet_id = belt.get("planet_id")

            # Determine current tier and recommend upgrade
            current_tier = self._detect_belt_tier(max_tp)
            upgrade = self._recommend_belt_upgrade(current_tier)

            if upgrade:
                recs.append(Recommendation(
                    priority=3,
                    category=RecommendationCategory.LOGISTICS,
                    title=f"Upgrade belt from {current_tier} to {upgrade}",
                    description=(
                        f"Belt carrying {item} is at {saturation:.0f}% saturation. "
                        f"Current tier: {BELT_TIERS.get(current_tier, {}).get('name', current_tier)}."
                    ),
                    estimated_impact=(
                        f"Increase throughput from "
                        f"{BELT_TIERS.get(current_tier, {}).get('throughput', 0)}/s to "
                        f"{BELT_TIERS.get(upgrade, {}).get('throughput', 0)}/s"
                    ),
                    implementation_effort=ImplementationEffort.TRIVIAL,
                    planet_id=planet_id,
                    item_name=item,
                    details={
                        "saturation_percent": saturation,
                        "current_tier": current_tier,
                        "recommended_tier": upgrade,
                    },
                ))
            else:
                # Already max tier -- recommend parallel lines
                recs.append(Recommendation(
                    priority=4,
                    category=RecommendationCategory.LOGISTICS,
                    title=f"Add parallel belt line for {item}",
                    description=(
                        f"Belt carrying {item} is at {saturation:.0f}% saturation "
                        f"and already at max tier (Mk.III). Add parallel belt lines."
                    ),
                    estimated_impact="Double throughput with parallel line",
                    implementation_effort=ImplementationEffort.MEDIUM,
                    planet_id=planet_id,
                    item_name=item,
                ))

        return recs

    def _analyze_scaling(self, factory_state: FactoryState) -> List[Recommendation]:
        """Identify scaling opportunities."""
        recs: List[Recommendation] = []

        for pid, planet in factory_state.planets.items():
            # Check for items with high consumption but low production
            for item_name, metrics in planet.production.items():
                if metrics.net_rate < 0 and abs(metrics.net_rate) > metrics.production_rate * 0.5:
                    # Consuming much more than producing
                    deficit_pct = abs(metrics.net_rate) / max(1, metrics.consumption_rate) * 100

                    recipe_recipes = []
                    item_id = self.db.get_item_id(item_name)
                    if item_id:
                        recipe_recipes = self.db.get_recipes_for_item(item_id)

                    if recipe_recipes:
                        recipe = recipe_recipes[0]
                        # Calculate additional assemblers needed
                        rate_per_asm = recipe.items_per_minute(
                            self.db.get_building_speed(recipe.building)
                        )
                        if rate_per_asm > 0:
                            additional = max(1, int(abs(metrics.net_rate) / rate_per_asm) + 1)

                            recs.append(Recommendation(
                                priority=3,
                                category=RecommendationCategory.PRODUCTION,
                                title=f"Scale up {item_name} production",
                                description=(
                                    f"{item_name} has a deficit of {abs(metrics.net_rate):.0f}/min. "
                                    f"Producing {metrics.production_rate:.0f}/min, "
                                    f"consuming {metrics.consumption_rate:.0f}/min."
                                ),
                                estimated_impact=f"Add {additional} {recipe.building}(s) to close deficit",
                                implementation_effort=ImplementationEffort.MEDIUM,
                                planet_id=pid,
                                item_name=item_name,
                                details={
                                    "current_production": round(metrics.production_rate, 1),
                                    "current_consumption": round(metrics.consumption_rate, 1),
                                    "deficit": round(abs(metrics.net_rate), 1),
                                    "additional_assemblers": additional,
                                    "building_type": recipe.building,
                                },
                            ))

        return recs

    def _recommend_power_source(self, deficit_mw: float) -> tuple:
        """Recommend the best power source for a given deficit.

        Returns:
            Tuple of (source_dict, count_needed).
        """
        if deficit_mw < 5:
            source = POWER_SOURCES["thermal"]
        elif deficit_mw < 30:
            source = POWER_SOURCES["fusion"]
        else:
            source = POWER_SOURCES["artificial_sun"]

        count = max(1, int(deficit_mw / source["mw"]) + 1)
        return source, count

    def _detect_belt_tier(self, max_throughput: float) -> str:
        """Detect belt tier from max throughput."""
        if max_throughput <= 6:
            return "mk1"
        elif max_throughput <= 12:
            return "mk2"
        return "mk3"

    def _recommend_belt_upgrade(self, current_tier: str) -> Optional[str]:
        """Recommend next belt tier upgrade."""
        upgrades = {"mk1": "mk2", "mk2": "mk3"}
        return upgrades.get(current_tier)

    def _generate_summary(self, recommendations: List[Recommendation]) -> Dict[str, Any]:
        """Generate summary of all recommendations."""
        by_category: Dict[str, int] = {}
        by_priority: Dict[int, int] = {}

        for rec in recommendations:
            cat = rec.category.value
            by_category[cat] = by_category.get(cat, 0) + 1
            by_priority[rec.priority] = by_priority.get(rec.priority, 0) + 1

        urgent = sum(1 for r in recommendations if r.priority <= 2)

        return {
            "total": len(recommendations),
            "urgent_count": urgent,
            "by_category": by_category,
            "by_priority": by_priority,
            "top_priority": recommendations[0].title if recommendations else "No recommendations",
        }
